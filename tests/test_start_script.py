import os
from pathlib import Path
import shutil
import subprocess


def test_start_rebuilds_frontend_after_source_upgrade(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shutil.copy2(root / 'start.command', tmp_path / 'start.command')
    (tmp_path / 'frontend' / 'node_modules').mkdir(parents=True)
    (tmp_path / 'frontend' / 'dist').mkdir()
    (tmp_path / 'frontend' / 'dist' / 'index.html').write_text('old build')
    bins = tmp_path / 'bin'; bins.mkdir(); log = tmp_path / 'npm.log'
    commands = {
        'uv': '#!/bin/sh\nif [ "$1" = run ] && [ "$3" = python ]; then echo 59999; fi\nexit 0\n',
        'npm': '#!/bin/sh\necho "$*" >> "$TASK_NPM_LOG"\nexit 0\n',
        'curl': '#!/bin/sh\nexit 0\n',
    }
    for name, script in commands.items():
        path = bins / name; path.write_text(script); path.chmod(0o755)
    env = {**os.environ, 'PATH': str(bins) + ':/usr/bin:/bin', 'DEEPSEEK_API_KEY': 'synthetic',
           'AGENT_FACTORY_NO_BROWSER': '1', 'TASK_NPM_LOG': str(log)}
    result = subprocess.run(['/bin/bash', str(tmp_path / 'start.command')], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    assert '--prefix frontend run build' in log.read_text()
