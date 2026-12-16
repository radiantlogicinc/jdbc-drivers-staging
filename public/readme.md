# JDBC drivers

`manifest.yaml` lists the JDBC drivers that RadiantOne IDDM can download and install by itself. It is published from a
private repository after review, so changes made here are overwritten.

| File | What it is |
| --- | --- |
| `manifest.yaml` | The drivers, each file pinned by Maven coordinates and SHA-256 |
| `manifest.yaml.sig` | Base64 Ed25519 signature of `manifest.yaml` |
| `jdbc-drivers-signing.pub.pem` | The public key that verifies the signature |

To verify the manifest yourself:

```bash
openssl base64 -d -A -in manifest.yaml.sig -out manifest.sig
openssl pkeyutl -verify -pubin -inkey jdbc-drivers-signing.pub.pem -rawin -in manifest.yaml -sigfile manifest.sig
```

The drivers belong to their vendors and are downloaded from Maven Central under their own licenses, which the manifest
names. The contents of this repository are released under the Apache License 2.0.
