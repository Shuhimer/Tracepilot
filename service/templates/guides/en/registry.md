#### Configure a package registry

1. Choose a package manager and enter an alias.
2. Paste the URL alone or load `pip.conf` (PyPI) or `.npmrc` (npm). Use only supported settings, up to 8 KiB of ASCII text, without credentials or comments.

Prefer HTTPS. Use HTTP only for trusted internal mirrors. Unencrypted downloads can be altered in transit.

Example `pip.conf`

```ini
[global]
index-url = https://pypi.org/simple/
```

#### Test and save

1. Enter an available package such as `requests` for PyPI.
2. Test the connection. Save after success. Retest after edits.

The runtime installs a package from the mirror. Choose a compatible wheel for PyPI or a package such as `lodash` for npm. If the test times out, check whether the runtime NetworkPolicy allows the registry and download hosts on their actual TCP ports.
