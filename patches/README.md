# urllib3 response limits

The Splunk UCC library used by this add-on requires `urllib3<2`, and the add-on
supports Splunk's Python 3.9 runtime. The build hook applies these upstream fixes
to the bundled urllib3 1.26.20 source:

- [CVE-2025-66418](https://github.com/urllib3/urllib3/commit/24d7b67eac89f94e11003424bcf0d8f7b72222a8)
  limits a decompression chain to five encodings.
- [CVE-2026-97689](https://github.com/urllib3/urllib3/commit/cd770b059b543be29298ea5c52afb0b1b090f5ed)
  bounds the reads for chunk headers and trailers.

Separately, the Aruba client requests and requires uncompressed responses to
avoid the remaining [streaming decompression issue](https://github.com/urllib3/urllib3/security/advisories/GHSA-2xpw-w6gg-jr37)
on its upstream network path. This policy applies to the Aruba session, while
other bundled libraries maintain their own session settings. An upstream server
or proxy must honor `Accept-Encoding: identity` for these requests.

The package version remains 1.26.20, so scanners that only check versions can
still report the backported advisories. The build checks both source hashes and
updates the installed wheel RECORD for the changed file. The `patch` utility
is required to build. Remove the backports and reevaluate the session policy
when a compatible urllib3 release includes the fixes.
