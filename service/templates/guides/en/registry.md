#### Configure a trusted HTTPS registry

1. Choose a package manager and enter an alias.
2. Paste or load `pip.conf` (PyPI) or `.npmrc` (npm). Use supported settings only, ASCII up to 8 KiB, without credentials or comments.

Example `pip.conf`

```ini
[global]
index-url = https://pypi.org/simple/
```

#### Test and save

1. Enter an available package such as `requests` for PyPI.
2. Test the connection. Save after success. Retest after edits.
