#!/bin/bash
#
# Tests for automate/drsecrets.sh with a throwaway EPDB database, throwaway RSA keys and a stand-in
# for the aws cli. Never reads ~/.drsecrets, the real keys or the network. Uses its own keyring entry
# names and its own /dev/shm folder, and removes both at the end.
#
# Needs the EPDB console tools and fcrypt built (any checkout):
#   EPDB_BIN=~/git/encrypted_password_database/console/linux   (epdb_auth_tool, epdb_test_db)
#   FCRYPT_BIN=~/git/fcrypt/console/linux                       (fcrypt, fdecrypt)
#   OCA_UPLOAD_SH=~/git/open_crypto/automate/oca_upload.sh   (default; the checkout with the drsecrets hook)
#   automate/tests/run_drsecrets_tests.sh
# epdb_test_db: cd $EPDB_BIN && make PROJECT=epdb_test_db

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DRS=${HERE}/../drsecrets.sh
EPDB_BIN=${EPDB_BIN:-${HOME}/git/encrypted_password_database/console/linux}
FCRYPT_BIN=${FCRYPT_BIN:-${HOME}/git/fcrypt/console/linux}
for t in ${EPDB_BIN}/epdb_auth_tool ${EPDB_BIN}/epdb_test_db ${FCRYPT_BIN}/fcrypt ${FCRYPT_BIN}/fdecrypt; do
    if [ ! -x ${t} ]; then
        echo "ERROR: missing ${t} (set EPDB_BIN / FCRYPT_BIN)"
        exit 1
    fi
done

# No real secret from the calling shell may leak into a test
unset $(compgen -v | grep -E '^(WEBULL_|FINVIZ_|COINBASE_|OSA_UPLOAD_KEY|OCA_UPLOAD_KEY|SSH_AUTH_SOCK|DRSECRETS_)')

umask 077
W=$(mktemp -d)
TAG=drstest$$
SHM=/dev/shm/drsecrets-${TAG}
PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); echo "ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL $*"; }
check() { local name=$1; shift; if "$@"; then ok "${name}"; else bad "${name}"; fi; }

cleanup() {
    for d in ${W}/file ${W}/master ${W}/pass ${W}/kms; do
        [ -f ${d}/drsecrets.conf ] && DRSECRETS_DIR=${d} ${DRS} lock > /dev/null 2>&1
    done
    rm -rf ${W} ${SHM} ${SHM}-kms
}
trap cleanup EXIT

PW='Test-Passw0rd-long-enough-1'
printf '%s\n' "${PW}" > ${W}/pw.txt
${EPDB_BIN}/epdb_test_db create ${W}/base.ehd "${PW}" 5 > /dev/null || { echo "ERROR: epdb_test_db create"; exit 1; }
# epdb_test_db record 1: Title "Entry 001", Username user1, Password P@ss<TAB>w0rd,1"q, a two line field 5
EXP_USER='user1'
EXP_PASS=$'P@ss\tw0rd,1"q'
EXP_Q=$'Q1? "blue"\nQ2? 42'

# Makes a DRSECRETS_DIR in $1 with slot $2, key source $3 and the test map
make_dir() {
    local d=$1 slot=$2 src=$3
    mkdir -p ${d}
    cp ${W}/base.ehd ${d}/drtrade_secrets.ehd
    cp ${W}/base.ehx ${d}/drtrade_secrets.ehx
    cat > ${d}/drsecrets.conf << EOF
DRSECRETS_USER=${slot}
DRSECRETS_KEY_SOURCE=${src}
EPDB_AUTH_TOOL=${EPDB_BIN}/epdb_auth_tool
FDECRYPT=${FCRYPT_BIN}/fdecrypt
DRSECRETS_SHM=${SHM}
EOF
    cat > ${d}/drsecrets.map << 'EOF'
# test map on the epdb_test_db records
webull   WEBULL_PAPER_APP_KEY      2  Entry 001
webull   WEBULL_PAPER_APP_SECRET   3  Entry 001
webull   WEBULL_PAPER_ACCOUNT_ID   5  Entry 001
webull   WEBULL_LIVE_APP_KEY       2  webull/live
finviz   FINVIZ_AUTH_TOKEN         2  Entry 002
EOF
}
add_slot() {
    ${EPDB_BIN}/epdb_auth_tool --password-file=${W}/pw.txt --add-rsa-key=$2 --add-username=$3 \
        $1/drtrade_secrets.ehd > /dev/null 2>&1
}

echo "--- key file"
D=${W}/file
make_dir ${D} ${TAG}-file file
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out ${D}/host.pem 2>/dev/null
openssl pkey -in ${D}/host.pem -pubout -out ${D}/host.pub
echo "DRSECRETS_KEY_FILE=${D}/host.pem" >> ${D}/drsecrets.conf
add_slot ${D} ${D}/host.pub ${TAG}-file
export DRSECRETS_DIR=${D}

OUT=$(${DRS} check)
check "check lists set and missing"  grep -q 'WEBULL_LIVE_APP_KEY .*missing' <<< "${OUT}"
check "check prints no values"       bash -c "! grep -qF 'user1' <<< \"\$1\"" _ "${OUT}"
check "unlock put the key in the keyring" bash -c "${DRS} status | grep -q 'in keyring'"

# Sourced in a new session keyring, as cron starts a job
R=$(keyctl session ${TAG} bash -c "trap 'echo caller-trap' USR1; source ${DRS} webull finviz; echo rc=\$?
  [ \"\${WEBULL_PAPER_APP_KEY}\" == '${EXP_USER}' ] && echo user-ok
  [ \"\${WEBULL_PAPER_APP_SECRET}\" == \$'P@ss\\tw0rd,1\"q' ] && echo pass-ok
  [ \"\${WEBULL_PAPER_ACCOUNT_ID}\" == \$'Q1? \"blue\"\\nQ2? 42' ] && echo multiline-ok
  [ \"\${FINVIZ_AUTH_TOKEN}\" == 'user2' ] && echo finviz-ok
  [ -z \"\${WEBULL_LIVE_APP_KEY+x}\" ] && echo missing-unset
  [ \$(declare -F | grep -c ' _drs_') -eq 0 ] && [ \$(compgen -v | grep -c '^_drs') -eq 0 ] && echo no-leftovers
  trap -p USR1 | grep -q caller-trap && echo trap-kept" 2>&1)
check "source returns 0 in a new session" grep -q 'rc=0' <<< "${R}"
check "Username field exported"        grep -q 'user-ok' <<< "${R}"
check "tab, comma and quote kept"      grep -q 'pass-ok' <<< "${R}"
check "two line value kept"            grep -q 'multiline-ok' <<< "${R}"
check "second group exported"          grep -q 'finviz-ok' <<< "${R}"
check "missing record leaves it unset" grep -q 'missing-unset' <<< "${R}"
check "no helper names left in the caller" grep -q 'no-leftovers' <<< "${R}"
check "caller trap kept"               grep -q 'trap-kept' <<< "${R}"
check "no key copy left in RAM"        bash -c "[ -z \"\$(ls -A ${SHM} 2>/dev/null)\" ]"

bash -c "source ${DRS} nosuchgroup" > /dev/null 2>&1
check "unknown group returns 64"       [ $? -eq 64 ]

# The key timed out or the server rebooted: the next load unlocks again by itself
KR=$(keyctl get_persistent @s)
keyctl unlink $(keyctl search ${KR} user drsecrets:${TAG}-file) ${KR} > /dev/null
R=$(bash -c "source ${DRS} webull; echo \${WEBULL_PAPER_APP_KEY}")
check "load unlocks again after the key is gone" [ "${R}" == "${EXP_USER}" ]

${DRS} lock
R=$(bash -c "source ${DRS} webull 2>/dev/null; echo rc=\$? key=\${WEBULL_PAPER_APP_KEY-unset}")
check "locked: source returns 3, nothing exported" [ "${R}" == "rc=3 key=unset" ]
check "locked: key gone from the keyring" bash -c "${DRS} status | grep -q 'not in keyring'"
${DRS} unlock
R=$(bash -c "source ${DRS} webull; echo \${WEBULL_PAPER_APP_KEY}")
check "unlock after lock"              [ "${R}" == "${EXP_USER}" ]

echo "--- wrong slot or no database"
sed -i "s/^DRSECRETS_USER=.*/DRSECRETS_USER=${TAG}-noslot/" ${D}/drsecrets.conf
bash -c "source ${DRS} webull" > /dev/null 2> ${W}/err.txt
check "slot not in the database fails" [ $? -eq 1 ]
${DRS} lock > /dev/null; rm -f ${D}/locked
sed -i "s/^DRSECRETS_USER=.*/DRSECRETS_USER=${TAG}-file/" ${D}/drsecrets.conf
mv ${D}/drtrade_secrets.ehd ${D}/x.ehd
bash -c "source ${DRS} webull" > /dev/null 2>&1
check "missing database fails"         [ $? -eq 1 ]
mv ${D}/x.ehd ${D}/drtrade_secrets.ehd

echo "--- upload key in an ssh-agent"
ssh-keygen -q -t ed25519 -N '' -C ${TAG} -f ${W}/up_key
head -c 48 /dev/urandom > ${W}/aes.key
${FCRYPT_BIN}/fcrypt --key=${W}/aes.key --outfile=${D}/upload_key.enc ${W}/up_key > /dev/null 2>&1
${FCRYPT_BIN}/fcrypt --key=${W}/aes.key --add-rsa-key=${D}/host.pub --rsa-key-username=${TAG}-file \
    ${D}/upload_key.enc > /dev/null 2>&1
cp ${W}/up_key.pub ${D}/upload_key.pub
R=$(bash -c "source ${DRS} upload; echo \${OSA_UPLOAD_KEY} \${OCA_UPLOAD_KEY}; ssh-add -l")
check "agent holds the upload key"     grep -q "${TAG} (ED25519)" <<< "${R}"
check "upload keys name the .pub"      grep -q "^${D}/upload_key.pub ${D}/upload_key.pub" <<< "${R}"
bash -c "source ${DRS} upload; source ${DRS} upload"
check "one agent only"                 [ $(pgrep -c -u $(id -u) -f "ssh-agent -a ${SHM}/agent.sock") -eq 1 ]

# osa_upload.sh and oca_upload.sh pick the agent up (rsync and ssh are stand-ins that record their args)
mkdir -p ${W}/bin ${W}/src
printf '#!/bin/bash\necho "SOCK=${SSH_AUTH_SOCK} $*" >> %s/rsync.log\n' ${W} > ${W}/bin/rsync
chmod +x ${W}/bin/rsync
for f in ${HERE}/../osa_upload.sh ${OCA_UPLOAD_SH:-${HOME}/git/open_crypto/automate/oca_upload.sh}; do
    [ -f ${f} ] || { echo "skip ${f} (not found)"; continue; }
    : > ${W}/rsync.log
    # the live pause / refused-hold files (osa_upload.sh, 11/10) must not decide this test
    PATH=${W}/bin:${PATH} OSA_UPLOAD_RETRIES=1 OCA_UPLOAD_RETRIES=1 DRSECRETS_SH=${DRS} \
        OSA_UPLOAD_OFF_FILE=${W}/osa_upload.off OSA_UPLOAD_REFUSED_FILE=${W}/osa_upload.refused \
        OCA_UPLOAD_OFF_FILE=${W}/oca_upload.off OCA_UPLOAD_REFUSED_FILE=${W}/oca_upload.refused bash -c \
        "source ${f}; \$(declare -F | awk '/ (osa|oca)_upload\$/ {print \$3}') ${W}/src" > /dev/null 2>&1
    check "$(basename ${f}) uses the agent and the .pub" \
        grep -q "SOCK=${SHM}/agent.sock .*-i ${D}/upload_key.pub -o IdentitiesOnly=yes" ${W}/rsync.log
done
${DRS} lock
check "lock stops the agent"           [ $(pgrep -c -u $(id -u) -f "ssh-agent -a ${SHM}/agent.sock") -eq 0 ]
rm -f ${D}/locked

echo "--- master key file (workstation)"
D=${W}/master
make_dir ${D} ${TAG}-master master
mkdir -p ${W}/master_cfg
head -c 48 /dev/urandom | base64 -w0 > ${W}/master_cfg/master.key
chmod 600 ${W}/master_cfg/master.key
rm -f ${D}/drtrade_secrets.ehd ${D}/drtrade_secrets.ehx
${EPDB_BIN}/epdb_test_db create ${D}/drtrade_secrets.ehd "$(cat ${W}/master_cfg/master.key)" 5 > /dev/null
echo "DRSECRETS_MASTER_KEY=${W}/master_cfg/master.key" >> ${D}/drsecrets.conf
export DRSECRETS_DIR=${D}
R=$(bash -c "source ${DRS} webull; echo \"\${WEBULL_PAPER_APP_SECRET}\"")
check "master key opens the database"  [ "${R}" == "${EXP_PASS}" ]
check "master: nothing in the keyring" bash -c "! keyctl search \$(keyctl get_persistent @s) user drsecrets:${TAG}-master > /dev/null 2>&1"
check "master: no key copy left in RAM" bash -c "[ -z \"\$(ls -A ${SHM} 2>/dev/null)\" ]"
${FCRYPT_BIN}/fcrypt --key=${W}/master_cfg/master.key --outfile=${D}/upload_key.enc ${W}/up_key > /dev/null 2>&1
cp ${W}/up_key.pub ${D}/upload_key.pub
R=$(bash -c "source ${DRS} upload; ssh-add -l")
check "master: agent holds the upload key" grep -q "${TAG} (ED25519)" <<< "${R}"
${DRS} lock
R=$(bash -c "source ${DRS} webull 2>/dev/null; echo rc=\$?")
check "master: locked returns 3"       [ "${R}" == "rc=3" ]
${DRS} unlock
head -c 48 /dev/urandom | base64 -w0 > ${W}/master_cfg/master.key
bash -c "source ${DRS} webull" > /dev/null 2>&1
check "wrong master key fails"         [ $? -eq 1 ]
${DRS} lock

echo "--- key file with a passphrase"
D=${W}/pass
make_dir ${D} ${TAG}-pass file
printf 'test-key-passphrase-123\n' > ${D}/key.pass
cat >> ${D}/drsecrets.conf << EOF
DRSECRETS_KEY_FILE=${D}/host.pem
DRSECRETS_KEY_PASSFILE=${D}/key.pass
EOF
DRSECRETS_DIR=${D} ${DRS} keygen-file > /dev/null
check "keygen-file wrote an encrypted key" grep -q 'ENCRYPTED PRIVATE KEY' ${D}/host.pem
add_slot ${D} ${D}/${TAG}-pass.pub ${TAG}-pass
R=$(DRSECRETS_DIR=${D} bash -c "source ${DRS} webull; echo \${WEBULL_PAPER_APP_KEY}")
check "passphrase key opens the database" [ "${R}" == "${EXP_USER}" ]

echo "--- KMS (stand-in aws cli)"
D=${W}/kms
make_dir ${D} ${TAG}-kms kms
cat > ${W}/bin/fake_aws << 'EOF'
#!/bin/bash
# Stand-in for "aws kms encrypt|decrypt": a marker + the encryption context + the data, base64 like
# the real cli. It is NOT encryption: the tests only check what drsecrets.sh does with the cli.
op=$2; ctx=""; f=""
for a in "$@"; do
    case "${prev}" in --encryption-context) ctx=${a} ;; --plaintext|--ciphertext-blob) f=${a#fileb://} ;; esac
    prev=${a}
done
case ${op} in
    encrypt) { printf 'FAKEKMS:%s:' "${ctx}"; cat "${f}"; } | base64 -w0; echo ;;
    decrypt) d=$(cat "${f}"); h="FAKEKMS:${ctx}:"
             [ "${d:0:${#h}}" == "${h}" ] || { echo "InvalidCiphertextException" >&2; exit 254; }
             printf '%s' "${d:${#h}}" | base64 -w0; echo ;;
esac
EOF
chmod +x ${W}/bin/fake_aws
cat >> ${D}/drsecrets.conf << EOF
DRSECRETS_KMS_KEY_ID=alias/drsecrets
DRSECRETS_AWS=${W}/bin/fake_aws
DRSECRETS_SHM=${SHM}-kms
EOF
export DRSECRETS_DIR=${D}
${DRS} keygen-kms > /dev/null
check "keygen-kms wrote the ciphertext and the .pub" [ -s ${D}/host_key.kms ] && [ -s ${D}/${TAG}-kms.pub ]
check "keygen-kms left no key in RAM"  bash -c "[ -z \"\$(ls -A ${SHM}-kms 2>/dev/null)\" ]"
# (the stand-in leaves the key readable inside host_key.kms; real KMS ciphertext is not)
no_plain_key() { ! ls ${D}/* | grep -v host_key.kms | xargs grep -l 'PRIVATE KEY' > /dev/null; }
check "no plain key file in the folder" no_plain_key
${DRS} keygen-kms > /dev/null 2>&1
check "keygen-kms refuses to overwrite" [ $? -ne 0 ]
add_slot ${D} ${D}/${TAG}-kms.pub ${TAG}-kms
R=$(bash -c "source ${DRS} webull; echo \"\${WEBULL_PAPER_APP_SECRET}\"")
check "KMS key opens the database"     [ "${R}" == "${EXP_PASS}" ]
${DRS} lock
echo 'DRSECRETS_KMS_CONTEXT=purpose=other' >> ${D}/drsecrets.conf
${DRS} unlock > /dev/null 2>&1
check "wrong KMS context fails"        [ $? -eq 1 ]
check "nothing in the keyring after a failed unlock" bash -c "${DRS} status | grep -q 'not in keyring'"

echo
echo "${PASS} passed, ${FAIL} failed"
[ ${FAIL} -eq 0 ]
