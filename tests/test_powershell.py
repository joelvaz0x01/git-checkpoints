#!/usr/bin/env python3

# Copyright 2026 Joel Vaz
# SPDX-License-Identifier: MIT

"""Runs test_powershell.ps1 under real PowerShell 7+ when it is installed (skipped otherwise).

Run from the repository root:  python3 -m unittest discover -s tests -p "test_*.py"
Set PWSH_BIN to point at a pwsh that is not on PATH.
"""
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(os.path.dirname(HERE), "skills", "git-checkpoints")
PWSH = os.environ.get("PWSH_BIN") or shutil.which("pwsh")


@unittest.skipUnless(PWSH, "PowerShell (pwsh) not installed; set PWSH_BIN to run")
class PowerShellFlow(unittest.TestCase):
    def test_agent_flow_under_powershell(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", DOTNET_SYSTEM_GLOBALIZATION_INVARIANT="1",
                   POWERSHELL_TELEMETRY_OPTOUT="1", DOTNET_CLI_TELEMETRY_OPTOUT="1",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        p = subprocess.run([PWSH, "-NoProfile", "-File", os.path.join(HERE, "test_powershell.ps1"),
                            "-SkillSrc", SKILL], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=280)
        out = p.stdout
        self.assertEqual(p.returncode, 0, out[-3000:])
        self.assertIn("0 failed", out)
        self.assertGreater(out.count("PASS "), 20)


if __name__ == "__main__":
    unittest.main(verbosity=1)
