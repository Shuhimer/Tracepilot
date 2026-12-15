#### Configure a package registry

1. Choose PyPI or npm and a unique alias for that manager. Start with an ASCII letter or digit. Use up to 64 letters, digits, `.`, `_` or `-`.
2. Paste the registry URL alone, enter a configuration below or load it from a file. Replace the example URL with your mirror’s base URL. For PyPI use the Simple API path, usually `/simple/`.

Prefer HTTPS. Use HTTP only for trusted internal mirrors. Anyone on the network path can alter unencrypted downloads.

**PyPI · HTTPS · `pip.conf`**

```ini
[global]
index-url = https://pypi.org/simple/
```

**PyPI · HTTP · `pip.conf`**

```ini
[global]
index-url = http://packages.internal:8081/pypi/simple/
trusted-host = packages.internal:8081
```

**npm · HTTPS · `.npmrc`**

```ini
registry=https://registry.npmjs.org/
strict-ssl=true
```

**npm · HTTP · `.npmrc`**

```ini
registry=http://packages.internal:8081/npm/
```

For HTTP PyPI, `trusted-host` is optional. Use the index host alone or include its exact port. Even if you omit the port or the setting, the worker trusts only `packages.internal:8081` in this example. Omit `trusted-host` for HTTPS.

#### Supported settings

- Use up to 8 KiB of printable ASCII with LF or CRLF line endings. Use each key once, without indentation, comments, credentials or tokens. URLs may contain up to 2,048 characters. Omit queries and fragments.
- `pip.conf` requires `[global]` and `index-url`. Optional settings include `timeout` (1–600 seconds), `retries` (0–10) and `disable-pip-version-check` (`true` or `false`).
- `.npmrc` requires `registry`. Optional settings are `strict-ssl=true`, `audit` and `fund` (`true` or `false`), `fetch-timeout` (1–600000 ms) and `fetch-retries` (0–10).

#### Test, save and verify

1. Enter a package on the mirror, such as `requests` or `lodash`, without a version or URL. Test the connection. The default worker uses the same configuration as a runtime job, without the default package ConfigMaps or shared cache.
2. You can save only after pip or npm successfully installs the package. Save within 10 minutes of starting the test. Retest if you edit any field or the result expires.
3. In the runtime profile, select the alias under PyPI or npm. Adding it from the profile selects it automatically. Save the profile, then select it in **Package registry diagnostics** and test the same package. Leave the other package field empty.

#### Troubleshoot by stage

- **Waiting or runtime environment** — Check worker capacity, the controller, Job, worker image and test deadline.
- **Package metadata (HTTP GET)** — For 404 check the base path and package name. For 401, 403 or 407 check gateway permissions.
- **Metadata timeout** — A socket timeout or HTTP 408 or 504 is a warning. Wait for the installation result. pip or npm uses your timeout and retry settings within the remaining test time.
- **Installation** — pip needs a wheel for the worker’s Python version and platform. This registration test skips dependencies. For npm check the archive and dependencies.
- **Network or TLS errors at either step** — Check worker DNS and runtime NetworkPolicy egress to registry and download hosts on their actual TCP ports. Check the certificate hostname and chain. For a private CA, ask the operator to include it in the runtime CA bundle (`RUNTIME_CA_CONFIG_MAP`).
