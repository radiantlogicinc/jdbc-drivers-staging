# JDBC drivers (staging)

This repository holds `jdbc-drivers.yaml`, the list of JDBC drivers RadiantOne IDDM can download and
install by itself. Changes are made here by pull request. When a pull request merges, the list is
signed and published to [radiantlogicinc/jdbc-drivers](https://github.com/radiantlogicinc/jdbc-drivers),
where the product reads it.

## Add or update a driver

1. Find the driver on Maven Central and pick the release. List its runtime dependencies from its POM;
   a self-contained ("uber") JAR has none.
2. Add or change the entry in `jdbc-drivers.yaml`, following the entries already there:
   - `driver` and each `dependencies` item: Maven coordinates and the SHA-256 of the exact file
     (`shasum -a 256 <file>`).
   - `driverClass`: the last class in the JAR's `META-INF/services/java.sql.Driver`.
   - `urlPattern`: the vendor's documented URL form, with `[hostname]`, `[port]` or `[dbname]`
     style placeholders.
   - `license`: name and URL; `vendor: true` for a vendor license the user must accept.
3. Raise `serial` by one.
4. Install the driver from the list on a FID cluster and attach the result to the pull request:
   the file on every node, and the class FID lists for it.

The **Check the driver list** workflow runs on every pull request. It downloads each JAR, checks it
against the SHA-1 Maven Central publishes and the SHA-256 in the list, checks the driver class, and
checks that the class accepts the URL pattern. It also fails if `serial` did not go up or a driver
was deleted. Run it locally with:

```bash
pip install -r tools/requirements.txt
python tools/validate.py jdbc-drivers.yaml --previous <(git show origin/main:jdbc-drivers.yaml)
```

## Withdraw a driver

Never delete a published driver. Set `status: withdrawn` on it and raise `serial`. Products stop
offering it; drivers already installed stay installed.

## Publishing

`.github/workflows/publish.yml` runs when `main` changes. It checks the list again, signs it with
the Ed25519 key in the `JDBC_DRIVERS_SIGNING_KEY` secret, and pushes four files to `jdbc-drivers`
with the deploy key in `JDBC_DRIVERS_DEPLOY_KEY`. Nothing else in this repository is published.
Run it by hand with **dry run** to check and sign without pushing.

The public half of the signing key is `keys/jdbc-drivers-signing.pub.pem`. The job stops if the
secret and this file don't match. To replace the key, change both in the same pull request, and
ship the new public key in a product release before the old one is retired.
