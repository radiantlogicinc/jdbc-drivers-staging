# JDBC drivers (staging)

`manifest.yaml` lists the JDBC drivers that RadiantOne IDDM can download and install by itself. We change it here by
pull request, and it is published to [jdbc-drivers](https://github.com/radiantlogicinc/jdbc-drivers).

**Publishing is off** until the whole flow is proven, including the product reading the published manifest.

## Change a driver

You never edit `manifest.yaml` by hand. In the **Actions** tab, run **Change a driver**:

| To | Choose | Fill in |
| --- | --- | --- |
| Take a newer release | `update` | The driver id, or nothing for all drivers |
| Add a driver | `add` | Id, Maven coordinates, name and URL pattern |
| Stop offering a release that is still safe | `deprecate` | Driver id and version |
| Stop a release that is unsafe or broken | `withdraw` | Driver id and version |

It opens a pull request with the checksums, driver class and dependencies filled in, and starts the checks. Every
Monday it does the same by itself for all drivers with a newer release. A person always reviews and merges.

The same commands work on your machine, with Python 3.10+, Java 21+ and Maven:

```bash
./drivers outdated
./drivers update mysql
./drivers add org.example:example-jdbc --id example --name "Example JDBC Driver" \
  --url-pattern "jdbc:example://[hostname][:port]/[dbname]"
./drivers check
```

## What gets checked

**Check the manifest** runs on every pull request. For each release it downloads the files and checks that:

- they match the repository's SHA-1 and the manifest's SHA-256
- the driver class is the one FID lists, and it runs on Java 21
- the driver accepts the URL pattern
- the dependencies are the ones Maven resolves

It also checks the rules below. GitHub can't block a merge on a failed check in a private repository on our plan, so
look at the result before you merge.

## The manifest's rules

The format follows the
[Connector Marketplace manifest standard](https://radiantlogic.atlassian.net/wiki/pages/viewpage.action?pageId=2016706579).

- **Every field is always there.** An empty value is written as `[]`.
- **A listed release never changes or disappears.** Only its status, product versions, license and URL pattern can be
  corrected. A driver's `id` is permanent.
- **Releases are listed newest first.** A new release goes at the top.
- **`status`** is one of:
  - `active`: offered to everyone whose product version fits.
  - `deprecated`: safe to keep, but no longer offered. A release becomes deprecated when a newer one replaces it.
  - `withdrawn`: unsafe or broken. Never installed, and never active again.
- **`minimumVersions` and `incompatibleVersions`** say which product versions a release runs on. `incompatibleVersions`
  holds known breaks, such as `from: "9.4.0"` with an optional `until`.

It differs from the connector manifest in three ways:

- Files are Maven coordinates instead of paths, because the product downloads drivers from Maven Central or a mirror.
- Ids are short names such as `mysql` instead of UUIDs.
- `serial` goes up with every change, so a product can refuse a manifest older than the one it has. If two pull requests
  raise it to the same number, run the second one's command again on the new `main`.

## Publishing

When a change merges, **Publish to jdbc-drivers** signs the manifest and opens a pull request on `jdbc-drivers`. Merging
that one is the release. `tools/publish.sh` lists the only files that are published.

The signing key is the `JDBC_DRIVERS_SIGNING_KEY` secret, and its public half is in `keys/`. To replace it, ship the new
public key in a product release before you sign with the new key.
