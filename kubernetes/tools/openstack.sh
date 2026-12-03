#!/bin/bash
# Admin access to Keystone on the Kubernetes platform : the openstack client, logged in with the admin account.
# Runs in a temporary pod with the image of the Job keystone-bootstrap and the variables of keystone-env (OS_*) :
# no password to type, conf.env not read. Run from the repository root :
#   ./kubernetes/tools/openstack.sh project list     one command
#   ./kubernetes/tools/openstack.sh                  interactive shell of the client (several commands, "exit" to quit)

export KUBECONFIG="$PWD/k3s.yaml"
POD_NAME="openstack-cli-$$"

if [ ! -f "$KUBECONFIG" ]; then
  echo "k3s.yaml not found : run this script from the repository root."
  exit 1
fi

# Image of the last Keystone bootstrap : same openstack client as the deployed data lake
IMAGE="$(kubectl -n datalake get job keystone-bootstrap -o jsonpath='{.spec.template.spec.containers[0].image}')"
if [ -z "$IMAGE" ]; then
  echo "Job keystone-bootstrap not found : deploy the data lake first (./start.sh --platform kubernetes -r)."
  exit 1
fi


###################################
# TEMPORARY POD
###################################
# Label name=keystone : allowed to reach Keystone by its NetworkPolicy, like the bootstrap Job. Component cli : never
# behind the Service keystone. Removed when the script ends (Ctrl-C included), stopped by itself after 2 hours anyway.
trap "kubectl -n datalake delete pod $POD_NAME --wait=false >/dev/null 2>&1" EXIT

cat << EOF | kubectl apply -f - >/dev/null
apiVersion: v1
kind: Pod
metadata:
  name: $POD_NAME
  namespace: datalake
  labels:
    app.kubernetes.io/name: keystone
    app.kubernetes.io/component: cli
    app.kubernetes.io/part-of: security-zone
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 65534
    runAsGroup: 65534
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: openstack
      image: $IMAGE
      imagePullPolicy: IfNotPresent
      command: ["sleep", "7200"]
      env:
        - name: HOME
          value: /tmp
      envFrom:
        - configMapRef:
            name: keystone-env
        - secretRef:
            name: keystone-env
      resources:
        requests: {cpu: 50m, memory: 64Mi}
        limits: {memory: 256Mi}
      securityContext:
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
EOF

if ! kubectl -n datalake wait --for=condition=Ready pod/$POD_NAME --timeout=120s >/dev/null; then
  echo "Pod $POD_NAME not ready :"
  kubectl -n datalake describe pod $POD_NAME | tail -n 15
  exit 1
fi


###################################
# OPENSTACK CLIENT
###################################
# -t only from a terminal : the interactive shell needs it, a pipe or another script must not get it
if [ -t 0 ]; then
  kubectl -n datalake exec -it $POD_NAME -- openstack "$@"
else
  kubectl -n datalake exec -i $POD_NAME -- openstack "$@"
fi
