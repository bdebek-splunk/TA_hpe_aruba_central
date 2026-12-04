# Changelog

## Unreleased

- Editing an account and changing the API Base URL or the Token URL requires the client secret
  to be entered again. Before, the stored secret was reused and sent to the new token URL, and a
  token to the new API Base URL. A user allowed to edit accounts but not to read secrets could
  use this to obtain them.
- An enable/disable request that also contains connection fields is validated like a normal edit.
- Every account save writes `action=account_validation` (INFO) with the user, the token and API hosts
  and whether the secret was kept or newly entered. It is written before the token request.
  A refused URL change writes `action=account_change_rejected` (WARNING).
- The DEBUG line `action=request` includes the host.
- Editing an account and changing the API Base URL or the Token URL requires the client secret
  to be entered again. Before, the stored secret was reused and sent to the new token URL, and a
  token to the new API Base URL. A user allowed to edit accounts but not to read secrets could
  use this to obtain them.
- An enable/disable request that also contains connection fields is validated like a normal edit.
- Every account save writes `action=account_validation` (INFO) with the user, the token and API hosts
  and whether the secret was kept or newly entered. It is written before the token request.
  A refused URL change writes `action=account_change_rejected` (WARNING).
- The DEBUG line `action=request` includes the host.
- Site Health collects every site. `sites-health` uses offset pagination, and the input stopped after
  the first page (100 sites). It now pages by `offset` with 1000 sites per request.
- `REQUESTS_CA_BUNDLE` is used when a proxy is configured in the add-on. Before, configuring a
  proxy made the add-on ignore it, so a TLS-inspecting proxy failed with `SSLError` even with the
  corporate CA in the bundle. A missing or empty bundle file is now reported with its path.
- Only `admin` and `sc_admin` can read the add-on's `storage/passwords` entries (client secrets,
  proxy password, cached tokens). Before, the generated `default.meta` gave read to everyone, so
  any role with `list_storage_passwords` could read them in clear text through the REST API.
- Creating, editing or deleting accounts, settings and inputs requires `admin_all_objects`.
  Before, `restmap.conf` had no capability checks, so any logged-in user reached the handlers.
  Saving an account sends requests to the entered URLs before the write is refused, so such a
  user could make Splunk call internal HTTPS hosts and read part of the response in the error.
- Inputs are checked on the server: the account must exist and AP Throughput's interface type must
  be `WIRELESS`, `WIRED` or `LTE`. Before, only the UI's select boxes limited them, so a REST call
  could save an input that failed on every run or silently collected `WIRELESS`. An existing input
  with an invalid interface type still collects `WIRELESS` and now logs
  `action=interface_type_invalid`.

## 1.3.0

- Companion app is now `aruba_central_poc`. Install it as a new app
  and remove the old one. Its dashboards and drilldowns are unchanged.

## 1.2.0

- App icon is the divi-divi tree (*Libidibia coriaria*).
- The Documentation page shows the same picture. Clicking it opens
  <https://en.wikipedia.org/wiki/Libidibia_coriaria> in a new window.
- The add-on is licensed under Apache-2.0.

## 1.1.0

- Wireless input defaults to 60 seconds. CPU and memory are point-in-time values from that input.
- AP Throughput accepts 60 seconds. The default stays 900 seconds because the API returns 5-minute samples
  and each run calls the API once per online AP.
- DEBUG logs every HTTP request without the token, the secret or the response body. INFO, WARNING and ERROR
  hide that line. Account validation uses the same log level.
- The add-on menu has a Documentation page next to Configuration.
- Companion app 1.1.0 replaces the Simple XML overview with Dashboard Studio dashboards for access points,
  one access point, throughput, devices, sites and alerts, with drilldowns between them. The dashboards
  and the Documentation page use the dark theme. Studio does not switch a dashboard when the user
  changes their preference. The companion app declares light and dark, so Search and the app chrome follow
  the user.

## 1.0.0

First release for HPE Aruba Networking New Central (GreenLake API). Not an upgrade of the classic
Aruba Central add-on: new app ID, new sourcetypes, new configuration.

- Account with OAuth2 client credentials (encrypted secret), validation on save, shared token cache.
- Inputs: Wireless (APs, swarms), AP Throughput (incremental, KV-store checkpoint per AP),
  Inventory (device inventory, devices), Site Health and Alerts (alerts de-duplicated by content hash).
- Cursor pagination, per-input rate limiter, retries for HTTP 429 (`Retry-After`), 5xx and connection errors.
- HTTP proxy support, logging tab, UCC monitoring dashboard, one-line error logs with `exc_l` categories.
- CIM: Inventory (Network) and Performance (CPU) for `aruba:central:ap`.
- Python 3.9 and 3.13; pure-Python dependencies only.
- Companion app `aruba_central_poc` 1.0.0 with the POC overview dashboard.
