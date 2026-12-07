#!/usr/bin/env bash
# Generate short-lived certificates for an isolated acceptance environment.
set -euo pipefail
umask 077

if [[ $# != 3 || ! $2 =~ ^[a-z0-9.-]+$ || ! $3 =~ ^[a-z0-9.-]+$ || $2 == "$3" ]]; then
  echo "Usage: $0 NEW_DIRECTORY OFFICE_DNS_NAME ORIGIN_DNS_NAME" >&2
  exit 2
fi
mkdir -- "$1"
cd -- "$1"
mkdir ca origin vm probe

make_ca() {
  openssl req -new -x509 -newkey rsa:2048 -noenc -sha256 -days 2 \
    -subj "/CN=Disposable edge TLS $1 CA" \
    -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
    -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout "ca/$1.key" -out "ca/$1.crt" >/dev/null 2>&1
}

issue() {
  local path=$1 ca=$2 name=$3 purpose=$4 serial=$5
  openssl req -new -newkey rsa:2048 -noenc -subj "/CN=$name" \
    -keyout "$path.key" -out "$path.csr" >/dev/null 2>&1
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=%s\nsubjectAltName=DNS:%s\n' \
    "$purpose" "$name" > "$path.ext"
  if [[ $serial == expired ]]; then
    touch ca/expired.index
    cat > ca/expired.cnf <<'EOF'
[ca]
default_ca=fixture_ca
[fixture_ca]
database=ca/expired.index
new_certs_dir=ca
serial=ca/expired.serial
policy=subject
[subject]
commonName=supplied
EOF
    openssl ca -batch -notext -rand_serial -md sha256 \
      -config ca/expired.cnf \
      -startdate 20000101000000Z -enddate 20000102000000Z \
      -cert "ca/$ca.crt" -keyfile "ca/$ca.key" -extfile "$path.ext" \
      -in "$path.csr" -out "$path.crt" >/dev/null 2>&1
  else
    openssl x509 -req -sha256 -days 1 -in "$path.csr" -extfile "$path.ext" \
      -CA "ca/$ca.crt" -CAkey "ca/$ca.key" -set_serial "$serial" \
      -out "$path.crt" >/dev/null 2>&1
  fi
  unlink "$path.csr"
  unlink "$path.ext"
}

make_ca office
make_ca origin
make_ca vm
make_ca vm-next
issue vm/server office "$2" serverAuth 0x11
issue origin/server origin "$3" serverAuth 0x21
issue vm/client vm vm-client.example.test clientAuth 0x31
issue probe/unapproved vm unapproved.example.test clientAuth 0x32
issue probe/wrong-ca office wrong-ca.example.test clientAuth 0x12
issue probe/same-serial vm-next same-serial.example.test clientAuth 0x31
issue probe/expired vm expired.example.test clientAuth expired
cp ca/vm.crt origin/vm-ca.crt
cp ca/origin.crt vm/origin-ca.crt
cp ca/office.crt probe/office-ca.crt
cp ca/origin.crt probe/origin-ca.crt
