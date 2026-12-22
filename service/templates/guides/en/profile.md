#### Set limits and registries

1. Name the profile. Set CPU, memory, temporary storage and run time within the displayed ranges and units.
2. Choose PyPI and npm separately. `System default` uses deployment settings. `Disabled` keeps the manager offline. Local installs still follow the install policy.

#### Choose an install policy for each manager

- `Standard` keeps the usual installation behavior.
- `Safe` defaults to wheels only for pip and skips npm install scripts by default.
- `Blocked` prevents installs through that manager, including local packages and automatic dependency restores. To test the other registry, clear the blocked manager’s package field in diagnostics.

These policies govern package managers. They do not sandbox arbitrary code.

#### Grant workspace access

1. Allow all workspaces or find specific ones by name or owner.
2. Save the profile. Select it in chat before sending a request.
