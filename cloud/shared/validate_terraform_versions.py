"""Check that each provider and registry module uses one version across roots."""

import json
import subprocess
import sys
from collections import defaultdict


def terraform_json(root, command):
    return json.loads(
        subprocess.check_output(
            ['terraform', f'-chdir={root}', command, '-json']))


def version_conflicts(roots):
    versions = defaultdict(lambda: defaultdict(set))
    for root in roots:
        providers = terraform_json(root, 'version')['provider_selections']
        for source, version in providers.items():
            versions['provider', source][version].add(root)

        # Terraform lists nested module calls too. Local modules have no version.
        for module in terraform_json(root, 'modules')['modules'] or []:
            if module['version']:
                versions['module', module['source']][module['version']].add(
                    f"{root} ({module['key']})")

    for (kind, source), selections in sorted(versions.items()):
        if len(selections) > 1:
            details = '\n'.join(
                f"  {version} in {', '.join(sorted(paths))}"
                for version, paths in sorted(selections.items()))
            yield f'Conflicting {kind} versions for {source}:\n{details}'


if __name__ == '__main__':
    errors = list(version_conflicts(sys.argv[1:]))
    if errors:
        sys.exit('\n'.join(errors))
