# Gen Agent Trust Hub

- Skill: `git-checkpoints`
- Source: `joelvaz0x01/git-checkpoints`
- Result: **pass**
- Checked: 2026-12-15T10:48:59.196Z
- Risk level: SAFE

The skill manages Git checkpoint commits and enforces security hygiene by scanning for secrets and blocking sensitive files. It can install git hooks and discover build commands from project metadata. It executes local commands and ingests project-specific files, so it should be used in trusted repositories.

Generated from the skills.sh audit feed by `tools/security_audit.py`.
Re-run the Security audits workflow to refresh this report.

