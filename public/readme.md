# JDBC drivers

The list of JDBC drivers RadiantOne IDDM can download and install by itself. It is published here
from a private staging repository after review. Don't edit this repository by hand: every change is
overwritten by the next publish.

| File | What it is |
|---|---|
| `jdbc-drivers.yaml` | The list. Each file is pinned by Maven coordinates and SHA-256. |
| `jdbc-drivers.yaml.sig` | Base64 Ed25519 signature of the exact bytes of `jdbc-drivers.yaml`. |
| `jdbc-drivers-signing.pub.pem` | The public key that verifies the signature. |

The product trusts the list only if the signature verifies with the public key it ships with, and
only if its `serial` is not lower than the list it already has. Otherwise it keeps the list it has.

Verify by hand:

```bash
base64 -d jdbc-drivers.yaml.sig > sig.bin
openssl pkeyutl -verify -pubin -inkey jdbc-drivers-signing.pub.pem -rawin \
  -in jdbc-drivers.yaml -sigfile sig.bin
```
