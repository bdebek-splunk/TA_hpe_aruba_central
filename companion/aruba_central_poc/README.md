# Aruba Central POC Dashboards (`aruba_central_poc`)

Search-head app with Dashboard Studio views for data collected by `TA_hpe_aruba_central`: overview,
access points, one access point, throughput, devices, sites and alerts. The views use Splunk's dark
theme. Studio keeps the theme stored in the view and does not switch it with the user preference.
Search and the app chrome follow the user because the app declares light and dark. Rows and single
values drill down between the views.

Requires `TA_hpe_aruba_central` on the search head.

Set the `aruba_central_index` macro to the index used by the add-on inputs. The macro defaults to
`index=main`. For example, if the inputs write to `aruba`, set this in `local/macros.conf`:

```
[aruba_central_index]
definition = index=aruba
```

The site filter accepts a site name, site ID, or wildcard pattern. Its default `*` also includes
events without site information. The Overview AP and session counts follow the selected time range.
The Throughput view shows transmit and receive rates in bit/s for each interface type and ranks up to
10 APs per interface type by their average combined transmit and receive rate.
