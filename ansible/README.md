
# ansible

This is the ansible part of bookcase-ops which deploys a few system-related containers into kubernetes, and a handful of applications.

If running this from Windows, you will need to run from WSL ( Windows Subsystem for Linux ); the last time I looked, ansible + helm didn't work all that well from Windows directly.

So you'll need to install [ansible](https://docs.ansible.com/ansible/latest/installation_guide/intro_installation.html), [helm](https://helm.sh/docs/intro/install/) and probably some [ansible galaxy](https://docs.ansible.com/ansible/latest/collections_guide/collections_installing.html) collections. I didn't come up with these names.

## Certificates

Since I use a non-standard `.randomnoun` top level domain on my dev machines, I have to create my own certificates using my own certificate authority (CA), rather
than using letsencrypt. If I find an easier way of doing this in future, I'll update this project.

Setting up the certificates and the various TLS certs are covered in [SETUP-CERTIFICATE.md](../setup/SETUP-CERTIFICATE.md)

## Helm repositories

We need a few helm repositories and plugins:

```
helm repo add democratic-csi https://democratic-csi.github.io/charts/
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo add nvdp https://nvidia.github.io/k8s-device-plugin
helm repo add gpu-helm-charts https://nvidia.github.io/dcgm-exporter/helm-charts
helm repo add traefik https://traefik.github.io/charts
helm repo update

helm plugin install https://github.com/databus23/helm-diff
```

## Node labels

One more complication is that some deployments must run on node with a GPU; I'll be labelling the bnenod05 node ( running on bnellm01 ) with a couple of labels to help with scheduling:

* gpu-vendor=nvidia
* gpu-model=rtx-3090

with the intention of labelling other nodes with other vendors/models once this all becomes obsolete in a year or two.

## System components

The system components installed are:

* **kubernetes-democratic-csi**
   * CSI stands for 'container storage interface', which is a way kubernetes abstracts away filesystems, which you'd think was already a good enough abstraction for most people.
   * `democratic-csi` is an [open source project](https://github.com/democratic-csi/democratic-csi) providing CSI drivers for for freenas ( now named TrueNAS ),  so you can do things like provision PVCs ( persistent volume claims ) on the nas.  
* **kubernetes-traefik**
   * an ingress is how you get network traffic into your applications in kubernetes. This one is [Traefik](https://traefik.io/traefik/), installed from the `traefik/traefik` helm chart ( pinned in the role's defaults ).
   * It runs as a DaemonSet on host ports 80 / 443 of one node ( `bnenod04`, which is where the app DNS names point ), with no LoadBalancer Service in front of it, because there's no real loadbalancer here ( [MetalLB](https://metallb.universe.tf/) [didn't work](https://metallb.universe.tf/configuration/calico/) either ).
   * I was running the F5 `nginx/kubernetes-ingress` controller before this. Ingresses name `traefik` as their class ( the `kubernetes.io/ingress.class` annotation ), and traefik ignores the `nginx.org/*` annotations that are still on some of them.
   * Two plugins are loaded: [htransformation](https://github.com/tomMoulard/htransformation) from the plugin catalog ( rewrites response headers, e.g. cookie paths ), and a custom `requestid` plugin ( `roles/kubernetes-traefik/files/requestid`, with unit tests ), which gives each request a random 32 character ID that apps and logs can use to trace it.
   * The access log is JSON, so that it can include that request ID.
* **prometheus**
   * prometheus is used for event monitoring and alerting. It's a time series database containing metrics scraped from the other containers in the cluster.
   * there's also an 'alertmanager' component which presumably manages alerts.
* **grafana**
   * gives you a nicer frontend to the metrics stored in prometheus
* **k8s-node-labels**
   * applies some GPU node labels (`gpu-vendor`, `gpu-model`) to the nodes that need them ( just `bnenod05` at the moment )
* **nvidia-device-plugin**
   * so this thing adds an `nvidia` RuntimeClass so pods run under containerd's nvidia runtime rather than plain `runc`.
   * it advertises `nvidia.com/gpu` as a schedulable resource for any node labelled `gpu-vendor=nvidia`, so the LLM engine pods can reserve GPUs 
* **dcgm-exporter**
   * [NVIDIA's DCGM exporter](https://github.com/NVIDIA/dcgm-exporter), publishing a bunch of GPU stats to prometheus
* **local-path-provisioner**
   * [Rancher's local-path-provisioner](https://github.com/rancher/local-path-provisioner), so the LLM engine pods can use local SSDs for models ( GGUFs, EXL3s etc )
   * which is hopefully a bit quicker than loading those over the network
* **kubernetes-coredns**
   * replaces CoreDNS's Corefile so non-cluster lookups go to my home DNS server first, then the ISP's, then google's, in that order, instead of a random pick from the node's resolver.
   * `*.dev.randomnoun` is sent to the home DNS server only

Arguably `prometheus` and `grafana` should have been installed with the other applications below, but hey.

Anyway to install these components into the kubernetes cluster, run:   

```
. vault-login.sh
ansible-playbook -vvv -e deployments=bnekub03 k8s_system_bnekub03.yml
```

To verify it's up, run

```
knoxg@bnekub03:~$ kubectl -n traefik get daemonset
knoxg@bnekub03:~$ kubectl -n traefik get pods                  # expect 1/1 Running
knoxg@bnekub03:~$ kubectl -n traefik logs ds/traefik --tail=20  # expect "Plugins loaded"
```

and when it doesn't start up properly, well, that's what google's for.

## Applications

The initial set of applications are:

* gitlab
* nexus2
* nexus3
* xwiki
* commafeed
* karakeep
* atuin
* wakapi

The LLM-related applications ( langfuse, litellm, ollama, sonar, tabbyapi, ninfer, mistralrs, sglang, vllm, llamacpp, strata, open-webui, pi, opencode, openhands and searxng ) are deployed
by a separate playbook, `k8s_llm_bnekub03.yml`; see [LLM applications](#llm-applications) below.

what I would suggest you do is to restrict to a specific app using `-e app=xxxxx` (see cmdline below), and deploy a single application at a time, 
fixing up the startup failures as you go.

### Why both nexus2 and nexus3 ?

You could probably just get by with nexus3, as it can hold maven artifacts just fine, but I'm using nexus2 for the same reason that sonatype still use nexus2 for maven central. Which is that nexus3, whilst admirably reinventing quite a lot of wheels, doesn't seem to have reached feature parity with nexus2 for maven repositories just yet.

## Installation

To install this stuff, run

```
. vault-login.sh
ansible-playbook -vvv -e deployments=bnekub03 k8s_apps_bnekub03.yml
```

Or to just install a single app, run

```
. vault-login.sh
ansible-playbook -vvv -e deployments=bnekub03 -e app=atuin k8s_apps_bnekub03.yml
```

 
And to check it's running:

```
knoxg@bnekub03:~$ kubectl -n dev-xwiki get deployments
NAME    READY   UP-TO-DATE   AVAILABLE   AGE
xwiki   1/1     1            1           5m53s
```

Use this sort of thing to scale it down

```
knoxg@bnekub03:~$ kubectl -n dev-xwiki scale deployments/xwiki --replicas=0
deployment.apps/xwiki scaled
```

## LLM applications

### Here be dragons 

The LLM-looking containers ( langfuse, litellm, ollama, sonar, tabbyapi, ninfer, mistralrs, sglang, vllm, llamacpp, strata, open-webui, pi, opencode, openhands and searxng ) live in their own playbook.
Head over to [SETUP-LLM.md](../setup/SETUP-LLM.md) because it's all a bit fiddly and things need to be created
and configured in the right order.  

To install all of them, run

```
. vault-login.sh
ansible-playbook -vvv -e deployments=bnekub03 k8s_llm_bnekub03.yml
```

Or to just install a single app, run

```
. vault-login.sh
ansible-playbook -vvv -e deployments=bnekub03 -e app=litellm k8s_llm_bnekub03.yml
```






