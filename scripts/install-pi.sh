#!/bin/sh
# Install pi while building the worker image.
set -eu
package=@earendil-works/pi-coding-agent
requested=${PI_VERSION:-1.10.0}
version=$(npm view "$package@$requested" version)
if [ "$requested" != latest ] && [ "$version" != "$requested" ]; then
    echo "Expected an exact pi version or latest; got $requested" >&2
    exit 1
fi

if ! npm install -g --ignore-scripts "$package@$version"; then
    # A newly published transitive dependency may be unavailable in a mirror.
    # Retry the same pi release with dependencies available when it shipped.
    cutoff=$(npm view "$package" time --json | node -e '
        const times = JSON.parse(require("fs").readFileSync(0, "utf8"));
        const published = Date.parse(times[process.argv[1]]);
        if (!Number.isFinite(published)) process.exit(1);
        console.log(new Date(published + 1000).toISOString());
    ' "$version")
    npm install -g --ignore-scripts --before="$cutoff" "$package@$version"
fi

installed=$(pi --version)
echo "Installed pi version: $installed"
[ "$installed" = "$version" ]
cd "$(npm root -g)/$package"
for file in LICENSE LICENSE.md LICENSE.txt; do
    if [ -f "$file" ]; then
        cp "$file" "${PI_LICENSE_FILE:-/usr/share/licenses/pi/LICENSE}"
        exit 0
    fi
done
# Some MIT releases declare the license but omit the license file from npm.
node -e 'if (require("./package.json").license !== "MIT") process.exit(1)'
