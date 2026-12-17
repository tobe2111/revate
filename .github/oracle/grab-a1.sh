#!/usr/bin/env bash
# 오라클 도쿄 무료 Arm 서버(urteam-runner)를 자리가 날 때까지 신청한다.
# 이미 있으면 아무것도 하지 않는다. 자리 없음은 실패로 치지 않는다.
set -euo pipefail

NAME="urteam-runner"
PUBKEY_FILE="$(dirname "$0")/urteam-runner.pub"
C="$(sed -n 's/^tenancy=//p' ~/.oci/config | head -1)"   # 루트 컴파트먼트
q() { oci "$@" 2>/dev/null; }

existing="$(oci compute instance list -c "$C" --display-name "$NAME" --all \
  --query "length(data[?\"lifecycle-state\"!='TERMINATED' && \"lifecycle-state\"!='TERMINATING'])" --raw-output)"
if [ "${existing:-0}" != "0" ]; then
  echo "already-exists"; echo "result=exists" >> "${GITHUB_OUTPUT:-/dev/null}"; exit 0
fi

AD="$(oci iam availability-domain list -c "$C" --query 'data[0].name' --raw-output)"

# 네트워크(없으면 만든다)
VCN="$(oci network vcn list -c "$C" --display-name urteam-vcn --query 'data[0].id' --raw-output || true)"
if [ -z "$VCN" ] || [ "$VCN" = "None" ] || [ "$VCN" = "null" ]; then
  VCN="$(oci network vcn create -c "$C" --display-name urteam-vcn --cidr-blocks '["10.0.0.0/16"]' \
    --dns-label urteam --wait-for-state AVAILABLE --query 'data.id' --raw-output)"
fi
IGW="$(oci network internet-gateway list -c "$C" --vcn-id "$VCN" --query 'data[0].id' --raw-output || true)"
if [ -z "$IGW" ] || [ "$IGW" = "None" ] || [ "$IGW" = "null" ]; then
  IGW="$(oci network internet-gateway create -c "$C" --vcn-id "$VCN" --is-enabled true \
    --display-name urteam-igw --wait-for-state AVAILABLE --query 'data.id' --raw-output)"
fi
RT="$(oci network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"' --raw-output)"
oci network route-table update --rt-id "$RT" --force \
  --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]" >/dev/null
SUBNET="$(oci network subnet list -c "$C" --vcn-id "$VCN" --display-name urteam-public --query 'data[0].id' --raw-output || true)"
if [ -z "$SUBNET" ] || [ "$SUBNET" = "None" ] || [ "$SUBNET" = "null" ]; then
  SUBNET="$(oci network subnet create -c "$C" --vcn-id "$VCN" --display-name urteam-public \
    --cidr-block 10.0.0.0/24 --dns-label pub --wait-for-state AVAILABLE --query 'data.id' --raw-output)"
fi

IMAGE="$(oci compute image list -c "$C" --operating-system 'Canonical Ubuntu' --operating-system-version '24.04' \
  --shape VM.Standard.A1.Flex --sort-by TIMECREATED --sort-order DESC --query 'data[0].id' --raw-output)"

for cfg in "4 24" "2 12" "1 6"; do
  set -- $cfg
  echo "trying ${1} OCPU / ${2} GB"
  if out="$(oci compute instance launch -c "$C" --availability-domain "$AD" --display-name "$NAME" \
      --shape VM.Standard.A1.Flex --shape-config "{\"ocpus\":$1,\"memoryInGBs\":$2}" \
      --image-id "$IMAGE" --subnet-id "$SUBNET" --assign-public-ip true \
      --boot-volume-size-in-gbs 50 --ssh-authorized-keys-file "$PUBKEY_FILE" \
      --query 'data.id' --raw-output 2>&1)"; then
    echo "created ${1} OCPU / ${2} GB"
    echo "result=created" >> "${GITHUB_OUTPUT:-/dev/null}"; exit 0
  fi
  if echo "$out" | grep -qiE 'out of (host )?capacity|InternalError|TooManyRequests'; then
    echo "no capacity (${1}/${2})"; continue
  fi
  if echo "$out" | grep -qiE 'LimitExceeded|QuotaExceeded'; then
    echo "limit reached for ${1}/${2}"; continue
  fi
  echo "$out" | grep -viE 'ocid1\.' | tail -5 >&2
  exit 1
done
echo "result=nocapacity" >> "${GITHUB_OUTPUT:-/dev/null}"
