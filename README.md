# Simtricity Emlite Python APIs, CLI and mediator server

[![Python test](https://github.com/cepro/simt-emlite/actions/workflows/python-test.yml/badge.svg)](https://github.com/cepro/simt-emlite/actions/workflows/python-test.yml)
[![Build and Push Docker Images](https://github.com/cepro/simt-emlite/actions/workflows/docker-image.yml/badge.svg)](https://github.com/cepro/simt-emlite/actions/workflows/docker-image.yml)

## Overview

This repository contains:

- API to connect to and send EMOP messages to Emlite meters
- a "mediator" server that talks gRPC relaying requests to the meters
- a CLI (emop) for sending messages to the meters (via the mediator server)

## CLIs

### Install and Configure

see <https://www.notion.so/Emop-and-mediators-CLI-setup-834d32be5c794add8716399ab186abe8>

### Use

#### emop

```sh
emop env_show
emop env_set prod

emop --help

emop csq EML2137580826
emop profile_log_1 --timestamp 2024-07-19T00:00 EML1411042768

emop prepay_balance EML2137580826
emop -s EML2244826972 prepay_send_token "99992385202946455555"

emop -s EML2244826972 tariffs_future_write --from-ts "2024-08-21T05:20:00" --unit-rate "0.175725" --standing-charge "0.503925" --ecredit-availability "10.0" --debt-recovery-rate "0.25" --emergency-credit "15.00"
```

## Scripts

### Profile Downloader

Downloads profile log 1 data for a single day from a specified meter using Supabase for meter info and connecting via the mediator client.

Usage:

```sh
python -m simt_emlite.cli.profile_download --serial EML1234567890 --date 2024-08-21
```

Example with config file:

```sh
python -m simt_emlite.cli.profile_download --config config.daily-hmce.properties
```

### Replicas Compare

Compares two replica folders containing dated CSV files, reporting files that are only in one folder or have different sizes. Optionally filter by date range.

Usage:

```
python -m simt_emlite.cli.replicas_compare <replica_dir_1> <replica_dir_2> [start_date] [end_date]
```

Examples:

```
# Compare all files in two replicas
python -m simt_emlite.cli.replicas_compare /path/to/replica1 /path/to/replica2

# Compare files within a date range
python -m simt_emlite.cli.replicas_compare /path/to/replica1 /path/to/replica2 2021-09-01 2021-09-30
```

### Replica Files Missing Records

Shell script that finds CSV files for 2025 with line counts not equal to 49, indicating missing records.

Usage:

```
./bin/replica-files-missing-records-2025 <replica_folder>
```

### Replica Check Missing

Scans a directory structure for missing daily CSV files within a specified date range, expecting files named like EML...-A-YYYYMMDD.csv in subdirectories.

Usage:

```
python -m simt_emlite.cli.replica_check_missing <root_dir> <start_date> <end_date>
```

## Setup

### Local Development

see also emlite.env below

```
> python3.13 -m venv .venv
> source .venv/bin/activate

(.venv)> pip install -U pip setuptools
(.venv)> pip install poetry

(.venv)> poetry install
```

### emlite.env

Copy emlite.env.example to ~/.simt/emlite.env and set secrets and variables as needed.

Or once already setup you can use `emop env_set local` to point at the local env file.

### Local build

build-wheels github workflow will do a cython build and publish the package so you won't need to do it locally. but if needed you can do the following (change platform if not on linux):

```sh
# setuptools build (without cibuildwheel):
python -m build

# cibuildwheel build (same as GitHub workflow):
cibuildwheel --platform linux
```

## Tests

```sh
poetry run test
```

## Publish

### Deployment Tags

- PyPI Package: Push a tag ending in `-package` (e.g. `0.1.0-package`)
- Server Docker Image: Push a tag ending in `-server` (e.g. `0.1.0-server`)

### Create App Meter Gateway

For deployments using `fly/fly-mediator-mgf.toml`:

```sh
fly launch --no-deploy --org microgridfoundry --config fly/fly-mediator-mgf.toml --name mediator-mgf

# Certificates are in lastpass or will need to be generated - see Authentication section below.
# SOCKS password also in lastpass.
fly secrets set  --config fly/fly-mediator-mgf.toml  \
    MEDIATOR_SERVER_CERT="$MEDIATOR_SERVER_CERT" \
    MEDIATOR_SERVER_KEY="$MEDIATOR_SERVER_KEY" \
    MEDIATOR_CLIENT_CERT="$MEDIATOR_CLIENT_CERT" \
    MEDIATOR_CLIENT_KEY="$MEDIATOR_CLIENT_KEY" \
    MEDIATOR_CA_CERT="$MEDIATOR_CA_CERT" \
    SOCKS_PASSWORD="$SOCKS_PASSWORD" \
    SUPABASE_ACCESS_TOKEN="$SUPABASE_ACCESS_TOKEN" \
    SUPABASE_ANON_KEY="$SUPABASE_ANON_KEY"

fly deploy --config fly/fly-mediator-mgf.toml
fly scale count 1 --config fly/fly-mediator-mgf.toml
fly ip allocate-v6 --private -a mediator-mgf
```

#### Client certificates provided to server

Why do we do this?

It was decided to make all connections to the server secure via certificates. Initially we wanted to have an internal port exposed for the jobs like the meter sync jobs which run in an ephemeral machine inside the same fly app as the server.

But you can't get auto machine start via flycast without exposing the insecure port in [[services]] ...

An alternative to this setup would be to have the jobs in a separate app and that app has the client certificates defined and then they would not be needed in the server setup here... Time permitting I think we can move to that setup later.

### Publish Docker Image to Fly

Whenever a tag is pushed the 'docker-image' github action will build and push an image to both ghcr and fly docker registries.

## gRPC

We use gRPC to generate a server and client for communication with the mediator.

The gRPC server uses the emlite-api to make calls to the meter.

### Code generation

```sh
cd simt_emlite/mediator/grpc
python grpc_codegen.py
```

### Authentication

Mediators use TLS certificates for authentication which is configured at the gRPC channel level.

We generate certificates for a CA, server and clients for each environment (prod, qa, local, etc.).

Generated keys can be found in Lastpass under "Mediator Mutual TLS Certificates".

#### Certificate Management CLI

The `certs` CLI generates and manages certificates. Public certificate output is
base64-encoded for environment files. Private keys stay on disk by default;
`--show-private-key` explicitly includes a server/client key in sensitive terminal
output. CA keys are never printed. New CA keys prompt for an encryption password;
issuance prompts for that password when loading the CA. Existing unencrypted CA
keys remain readable. `certs init local --unencrypted-ca` is available for local
development.

```sh
# Initialize CA for an environment (first step)
certs init prod

# Generate server certificate (signed by CA)
certs server prod

# Generate client certificates with embedded identifiers
# The client_id becomes the certificate's CN (Common Name)
# The --ou flag sets the Organizational Unit (role) for authorization
certs client prod mgf-scheduler --ou internal      # Internal client
certs client prod partner-xyz --ou partner         # Partner client

# List all issued certificates for an environment
certs list prod

# Display certificate details
certs info ~/.simt/certs/prod/clients/mgf-scheduler.cert
```

**Client Identity and Authorization:**

- `client_id` (CN): Unique identifier for the client (e.g., "mgf-scheduler", "partner-xyz")
- `--ou` (OU): Role for authorization grouping:
  - `internal`: Full access to all gRPC methods
  - `partner`: Read-only access (readElement, GetInfo, GetMeters)
  - `readonly`: Info methods only (GetInfo, GetMeters)

The server extracts the client identity from the peer certificate and uses it for:

- Structured logging (client_id appears in logs)
- Authorization (role-based access to gRPC methods)

Certificates are stored in `~/.simt/certs/<env>/`.

#### Transport and staged role enforcement

Both endpoints require complete mTLS credentials by default. Missing, partial,
empty, malformed, expired or not-yet-valid certificate configuration fails before
opening a channel/listener. Startup warns when a certificate expires within 30
days. For plaintext local development, explicitly set
`MEDIATOR_ALLOW_INSECURE=true` on both endpoints and remove all certificate
variables there. Partial credentials still fail, even with this opt-in. Never set
this flag in a deployed environment.

The Fly and Docker adapters also default to `use_cert_auth=True` and pass role
mode/revocations to new mediators. Docker now honours that argument instead of
forcing plaintext. An explicit `use_cert_auth=False` requires the same local
plaintext opt-in and no server credentials in the spawning process.

`MEDIATOR_AUTHORIZATION_MODE=enforce` is the default and is proposed in the MGF
Fly configuration. It makes partner clients read-only and rejects unrecognised
roles. For a phased rollout, explicitly select `audit`: every caller must still
authenticate with mTLS, and revoked/expired client certificates are still rejected,
but role violations are allowed and logged as `role permission would be denied`.
Streaming methods remain blocked in both modes.

The old `DISABLE_CERT_AUTH=true` bypass now prevents startup. Remove it from the
deployment configuration and from any overriding deployment secrets. Before
enforcement, inventory every caller, provision unique CNs and correct OUs, then
use audit logs to identify legitimate operations needing permission changes.
Choose audit explicitly for the first deployment if that inventory is incomplete;
switch to enforce once unexpected violations are resolved. Roll back to audit if
needed, while retaining mTLS and certificate revocation. This change does not
deploy itself or change any running machine.

Server certificates include the existing logical service name `cepro-mediators`,
which the client verifies, plus any endpoint SANs supplied via `--san`. This
retains compatibility with existing clients. Clients sharing a CA trust that
logical service identity; this is not individual-machine pinning. Permissions
apply to RPC methods across the mediator's meter registry; they do not implement
per-partner meter ownership restrictions.

#### Expiry monitoring, renewal and client revocation

```sh
# Run daily under your monitoring/cron service; alert on a nonzero exit.
certs check mgf --warn-days 30

# Record a compromised client's serial locally and print the complete denylist.
certs revoke mgf ~/.simt/certs/mgf/clients/axle.cert
```

The expiry command reads the actual certificate files, including the CA and
server, rather than trusting the issuance registry. Exit status 1 means a
certificate is expired, not yet valid, within the warning window, or no certificates
exist. Monitoring must run where the current issuance directory is available;
this does not inspect deployed secrets or automatically send alerts.

`revoke` verifies the client belongs to the environment's CA, records its serial
in `revoked.json`, and prints `MEDIATOR_REVOKED_SERIALS` as comma-separated hex
serials. Apply that **complete** list to every mediator deployment and restart all
server machines. The server validates the list at startup and checks it on every
RPC, even on existing TLS channels. Audit mode cannot bypass it. Local recording
alone does not revoke access on running servers. This is application-level client
revocation, not CRL/OCSP; server or CA compromise requires replacing certificates
and updating trust on all clients.

Renewal remains an operator action: retain the old public certificate/serial,
generate replacement keys and certificates under the existing CA, distribute each
client's own credentials securely, and restart clients/servers to reload them.
The existing server/client generation commands replace the corresponding files,
so retain any old public certificate needed for subsequent revocation first.
Verify a read and, for internal callers, an authorised write before retiring old
credentials. Revoke compromised old client certificates even after replacements
are issued; reissuing a CN alone does not invalidate the old certificate. A CA
rotation needs a coordinated trust-bundle rollout; do not run `certs init` as a
routine leaf renewal. Leaf issuance refuses lifetimes extending beyond the CA.

#### Manual Certificate Generation (Legacy)

For reference, the original openssl commands are documented below:

<details>
<summary>CA Certificate</summary>

```sh
openssl genrsa -out mediators-ca-private.key 4096

openssl req -new -x509 \
  -key mediators-ca-private.key -sha256 \
  -subj "/C=GB/ST=England/L=Bristol/O=Cepro/CN=cepro-mediators CA" \
  -days 3650 -out mediators-ca.cert
```

</details>

<details>
<summary>Server Certificate</summary>

```sh
openssl genrsa -out mediators-server-private.key 4096

openssl req -new \
  -key mediators-server-private.key \
  -out mediators-server.csr \
  -config mediators-server-openssl.cnf

openssl x509 -req -in mediators-server.csr \
  -CA mediators-ca.cert \
  -CAkey mediators-ca-private.key \
  -CAcreateserial \
  -out mediators-server.cert \
  -days 365 -sha256 -extensions v3_ext -extfile mediators-server-openssl.cnf
```

mediators-server-openssl.cnf:

```ini
[req]
default_bits = 2048
prompt = no
default_md = sha256
req_extensions = req_ext
distinguished_name = dn

[dn]
C = GB
ST = England
L = Bristol
O = Cepro
CN = cepro-mediators

[req_ext]
subjectAltName = @alt_names

[alt_names]
DNS.1 = cepro-mediators

[v3_ext]
subjectAltName = @alt_names
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
```

</details>

<details>
<summary>Client Certificates</summary>

Generate a separate set for each external party and a set for Cepro for each environment.

```sh
openssl genrsa -out mediators-client-cepro-private.key 4096

openssl req -new \
  -key mediators-client-cepro-private.key \
  -out mediators-client-cepro.csr \
  -subj "/C=GB/ST=England/L=Bristol/O=Cepro/CN=cepro-mediators"

openssl x509 -req \
  -in mediators-client-cepro.csr \
  -CA mediators-ca.cert \
  -CAkey mediators-ca-private.key \
  -CAcreateserial \
  -out mediators-client-cepro.cert -days 365 -sha256
```

</details>
