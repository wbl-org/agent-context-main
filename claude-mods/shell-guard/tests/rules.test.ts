import { describe, expect, test } from 'claude-code/testing'

import { analyze, MARKER, printedFiles, refusal, removedWorktrees, type Facts, type Shell } from '../hooks/rules'

const WINDOWS: Facts = { windows: true, utf8: true }
const RAW_PYTHON: Facts = { ...WINDOWS, utf8: false }
const LINUX: Facts = { windows: false, utf8: false }
const REAL_PYTHON3: Facts = { ...WINDOWS, realPython3: true }

const entries = (command: string, shell: Shell, facts: Facts) => analyze(command, shell, facts).findings.map(f => f.entry)
const fixed = (command: string, shell: Shell, facts: Facts) => analyze(command, shell, facts).fixed
const heredoc = (lines: number) => `cat > notes.md <<'EOF'\n${Array.from({ length: lines }, (_, k) => `line ${k}`).join('\n')}\nEOF`

describe('environment dumps', () => {
  const ENTRY = 'environment-dump-leaks-secrets.md'

  test('a whole environment or .env dump is refused, with advice and no corrected command', () => {
    for (const command of ['env', 'printenv', 'set', 'export -p', 'declare -x', 'env | sort', 'A=$(date) env', 'env # $(x)', 'cat .env', 'cat ./app/.env.local', 'cat .env.test', 'cat a.ts .env']) {
      const report = analyze(command, 'bash', LINUX)
      expect(report.findings.map(f => f.entry)).toEqual([ENTRY])
      expect(report.fixed).toBeUndefined()
    }
    expect(refusal(analyze('env', 'bash', LINUX))).toContain('names only')
  })

  test('a PowerShell environment or .env dump is refused', () => {
    for (const command of ['Get-ChildItem Env:', 'gci env:', 'ls Env:\\', 'dir env:*', 'Get-Content .env', 'type .env', 'Get-ChildItem Env: | Format-Table', 'Get-ChildItem Env: | Format-Table -AutoSize', 'gci env: | ft -Wrap', 'Get-ChildItem Env: | Format-List *', 'Get-ChildItem Env: | Format-Table Name, Value',
      'Get-ChildItem Env: | Format-Table Name, @{n="v";e={$_.Value}}',
      'Get-ChildItem Env: | Format-Table Name,@{n="v";e={$_.Value}}',
      'Get-ChildItem Env: | Format-Table V*',
      'Get-ChildItem Env: | Format-Table *e',
      'Get-ChildItem Env: | Format-Table ?alue',
      'Get-ChildItem Env: | Format-Table Name -GroupBy:Value',
      'Get-ChildItem Env: | Format-List Name -GroupBy:Value',
      'gci env: | ft Name -g:Value',
      'Get-ChildItem Env: | Format-Table Name,Val`ue']) {
      expect(entries(command, 'powershell', WINDOWS)).toEqual([ENTRY])
    }
  })

  test('names only, one named key, captured, redirected or unrelated commands run', () => {
    for (const command of [
      'env | cut -d= -f1',
      'env | grep -c KEY',
      'printenv HOME',
      'env > vars.txt',
      'x=$(env)',
      'env FOO=1 node app.js',
      'cat .env.example',
      'cat .env.defaults',
      'cat .envrc.md',
      'export $(cat .env | xargs)',
      'export $(grep -v "^#" .env | xargs) && npm start',
      'printenv $(echo HOME)',
      'printenv `echo HOME`',
      'declare -x $(echo A=1)',
      'set $(cat args.txt)',
      'set -e',
      'export FOO=1',
    ]) {
      expect(entries(command, 'bash', LINUX)).toEqual([])
    }
    for (const command of ['Get-ChildItem Env: | Select-Object Name', 'Get-ChildItem Env:PATH', 'Get-ChildItem Env:* | Select-Object -ExpandProperty Name', '$x = Get-ChildItem Env:', 'Get-ChildItem Env: | Format-Table Name', 'gci Env: | ft Name', 'Get-ChildItem Env: | Format-Table -Property Name', 'gci Env: | ft -Property:Name']) {
      expect(entries(command, 'powershell', WINDOWS)).toEqual([])
    }
  })

  test('the marker lets a dump through', () => {
    expect(entries(`env ${MARKER}`, 'bash', LINUX)).toEqual([])
  })
})

describe('file prints', () => {
  const ENTRY = 'large-file-printed-through-a-shell.md'
  const sized = (files: Record<string, number>): Facts => ({ ...LINUX, fileBytes: files })

  test('a large file printed whole is refused, with advice and no corrected command', () => {
    const report = analyze('cat src/app.ts', 'bash', sized({ 'src/app.ts': 8000 }))
    expect(report.findings.map(f => f.entry)).toEqual([ENTRY])
    expect(report.fixed).toBeUndefined()
    expect(refusal(report)).toContain('`offset: 1` and an explicit `limit: 60`')
    expect(refusal(report)).not.toContain('omitting')
    expect(refusal(report)).not.toContain('limit: 150')
    expect(entries('Get-Content .\\app.ts -Raw', 'powershell', sized({ '.\\app.ts': 9000 }))).toEqual([ENTRY])
    expect(entries('type app.ts', 'powershell', sized({ 'app.ts': 9000 }))).toEqual([ENTRY])
  })

  test('a small file or a file of unknown size runs', () => {
    expect(entries('cat small.ts', 'bash', sized({ 'small.ts': 7999 }))).toEqual([])
    expect(entries('cat unknown.ts', 'bash', sized({}))).toEqual([])
    expect(entries('cat unknown.ts', 'bash', LINUX)).toEqual([])
  })

  test('a print that something else bounds or consumes runs', () => {
    const big = sized({ 'a.ts': 90000 })
    expect(entries('cat a.ts | rg foo', 'bash', big)).toEqual([])
    expect(entries('cat a.ts > b.ts', 'bash', big)).toEqual([])
    expect(entries('x=$(cat a.ts)', 'bash', big)).toEqual([])
    expect(entries('Get-Content a.ts -TotalCount 20', 'powershell', big)).toEqual([])
    expect(entries('cat > a.ts <<EOF\nhello\nEOF', 'bash', big)).toEqual([])
    expect(entries('cat a.ts &> b.ts', 'bash', big)).toEqual([])
    expect(entries('cat a.ts 1>> b.ts', 'bash', big)).toEqual([])
    expect(entries('Get-Content a.ts *> b.ts', 'powershell', big)).toEqual([])
  })

  test('a print whose stdout still reaches the context is refused', () => {
    const big = sized({ 'a.ts': 90000 })
    expect(entries('cat a.ts 2>/dev/null', 'bash', big)).toEqual([ENTRY])
    expect(entries('cat a.ts 2>&1', 'bash', big)).toEqual([ENTRY])
    expect(entries('cat a.ts >&2', 'bash', big)).toEqual([ENTRY])
    expect(entries('Get-Content a.ts 2>$null', 'powershell', big)).toEqual([ENTRY])
  })

  test('the path follows an earlier cd, and a computed path is not named', () => {
    expect(printedFiles('cd "C:/repo" && cat src/a.ts', 'bash')).toEqual(['C:/repo/src/a.ts'])
    expect(printedFiles('cd /c/repo && cd src; cat a.ts /tmp/b.ts', 'bash')).toEqual(['/c/repo/src/a.ts', '/tmp/b.ts'])
    expect(printedFiles('cd "$HOME" && cat a.ts', 'bash')).toEqual(['a.ts'])
    expect(printedFiles('cat "$FILE" *.ts ~/a.ts', 'bash')).toEqual([])
    expect(printedFiles('rg foo a.ts && echo cat b.ts', 'bash')).toEqual([])
    expect(entries('cd C:/repo && cat a.ts', 'bash', sized({ 'C:/repo/a.ts': 8000 }))).toEqual([ENTRY])
  })

  test('sed -n ranges are refused above 150 lines in total', () => {
    expect(entries("sed -n '1,150p' a.ts", 'bash', LINUX)).toEqual([])
    expect(entries("sed -n '1,151p' a.ts", 'bash', LINUX)).toEqual([ENTRY])
    expect(entries("cd repo && sed -n '1,100p;200,300p' a.ts", 'bash', LINUX)).toEqual([ENTRY])
    expect(entries("sed -n '1,500p' a.ts | rg foo", 'bash', LINUX)).toEqual([])
    expect(entries("sed -n '1,500p'", 'bash', LINUX)).toEqual([])
    expect(entries("sed -n '/start/,/end/p' a.ts", 'bash', LINUX)).toEqual([])
    expect(entries("sed '1,500d' a.ts", 'bash', LINUX)).toEqual([])
  })

  test('the marker lets a large print run', () => {
    expect(entries(`cat a.ts ${MARKER}`, 'bash', sized({ 'a.ts': 90000 }))).toEqual([])
  })
})

describe('python3', () => {
  test('becomes python on Windows only', () => {
    expect(fixed('python3 scripts/x.py --check', 'bash', WINDOWS)).toBe('python scripts/x.py --check')
    expect(fixed('$v = python3 -V', 'powershell', WINDOWS)).toBe('$v = python -V')
    expect(entries('python3 x.py', 'bash', LINUX)).toEqual([])
    expect(entries('cd repo && python3 -m pytest', 'bash', WINDOWS)).toEqual(['windows-python3-store-alias.md'])
    expect(entries('FOO=1 python3 x.py', 'bash', WINDOWS)).toEqual(['windows-python3-store-alias.md'])
    expect(entries('python3 x.py', 'powershell', WINDOWS)).toEqual(['windows-python3-store-alias.md'])
  })

  test('is left alone as an argument, a path or quoted text', () => {
    expect(entries('which python3 && /usr/bin/python3 x.py && echo "python3 x.py"', 'bash', WINDOWS)).toEqual([])
    expect(entries('grep python3 setup.cfg && .venv/bin/python3 x.py', 'bash', WINDOWS)).toEqual([])
  })

  test('is found after env, xargs and Bash reserved words', () => {
    expect(fixed('env FOO=1 python3 x.py', 'bash', WINDOWS)).toBe('env FOO=1 python x.py')
    expect(fixed('ls *.py | xargs python3', 'bash', WINDOWS)).toBe('ls *.py | xargs python')
    expect(fixed('for f in a b; do python3 x.py; done', 'bash', WINDOWS)).toBe('for f in a b; do python x.py; done')
    expect(fixed('if python3 x.py; then echo ok; fi', 'bash', WINDOWS)).toBe('if python x.py; then echo ok; fi')
  })

  test('is left alone when a real python3 is installed', () => {
    expect(entries('python3 scripts/x.py --check', 'bash', REAL_PYTHON3)).toEqual([])
    expect(entries('$v = python3 -V', 'powershell', REAL_PYTHON3)).toEqual([])
    expect(entries('python3 x.py', 'bash', { ...WINDOWS, realPython3: false })).toEqual(['windows-python3-store-alias.md'])
  })

  test('is left alone when looked up with command -v', () => {
    expect(entries('command -v python3', 'bash', WINDOWS)).toEqual([])
    expect(entries('command -V python3 || echo missing', 'bash', WINDOWS)).toEqual([])
  })
})

describe('stderr in parsed JSON', () => {
  test('is dropped from a pipe into a JSON reader', () => {
    expect(fixed('gh pr view 1 --json title 2>&1 | jq .title', 'bash', LINUX)).toBe('gh pr view 1 --json title | jq .title')
    expect(fixed('node build.js |& jq .', 'bash', LINUX)).toBe('node build.js | jq .')
    expect(fixed('gh api user 2>&1 | ConvertFrom-Json', 'powershell', WINDOWS)).toBe('gh api user | ConvertFrom-Json')
    expect(fixed(`gh api user 2>&1 | python -c "import json, sys; print(json.load(sys.stdin))"`, 'bash', WINDOWS)).toBe(
      `gh api user | python -c "import json, sys; print(json.load(sys.stdin))"`,
    )
  })

  test('is dropped from a JSON file', () => {
    expect(fixed('python x.py > out.json 2>&1', 'bash', WINDOWS)).toBe('python x.py > out.json')
    expect(fixed('python x.py &> out.json', 'bash', WINDOWS)).toBe('python x.py > out.json')
  })

  test('passes when no JSON reader gets it', () => {
    expect(entries('python x.py 2>&1 > out.json', 'bash', WINDOWS)).toEqual([])
    expect(entries('npm test 2>&1 | tail -n 20', 'bash', WINDOWS)).toEqual([])
    expect(entries('gh api user 2>/dev/null | jq .login', 'bash', WINDOWS)).toEqual([])
    expect(entries('python x.py | jq .', 'bash', WINDOWS)).toEqual([])
    expect(entries('echo "2>&1 | jq"', 'bash', WINDOWS)).toEqual([])
  })

  test('passes into a reader of raw lines', () => {
    expect(entries("npm run build 2>&1 | jq -R 'fromjson? | .level'", 'bash', LINUX)).toEqual([])
    expect(entries('npm run build 2>&1 | jq --raw-input .', 'bash', LINUX)).toEqual([])
    expect(entries('npm run build 2>&1 | jq -rR .', 'bash', LINUX)).toEqual([])
  })

  test('is still found when -R appears only in quoted text', () => {
    expect(entries("npm run build 2>&1 | jq '.x -R'", 'bash', LINUX)).toEqual(['stderr-merged-into-json-output.md'])
    expect(entries('npm run build 2>&1 | jq --arg x " -R " .', 'bash', LINUX)).toEqual(['stderr-merged-into-json-output.md'])
  })

  test('takes the all-streams prefix of the shell only', () => {
    expect(entries('python x.py *> out.json', 'bash', WINDOWS)).toEqual([])
    expect(entries('python x.py &> out.json', 'powershell', WINDOWS)).toEqual([])
    expect(fixed('python x.py *> out.json', 'powershell', WINDOWS)).toBe('python x.py > out.json')
  })

  test('a Bash glob before > is not a descriptor', () => {
    expect(entries('ls *> out.json', 'bash', LINUX)).toEqual([])
    expect(fixed('gh api user *> out.json', 'powershell', WINDOWS)).toBe('gh api user > out.json')
  })
})

describe('long heredocs', () => {
  test('are refused with advice', () => {
    const report = analyze(heredoc(25), 'bash', WINDOWS)
    expect(report.findings.map(f => f.entry)).toEqual(['agent-bash-tool-rejects-valid-heredoc.md'])
    expect(report.fixed).toBeUndefined()
    expect(refusal(report)).toContain('Write tool')
    expect(refusal(report)).toContain('`file_path` and `content`')
    expect(refusal(report)).toContain('Read an existing file first')
    expect(entries(`python - <<'PY'\n${Array.from({ length: 25 }, (_, k) => `line ${k}`).join('\n')}\nPY`, 'bash', WINDOWS)).toEqual(['agent-bash-tool-rejects-valid-heredoc.md'])
  })

  test('literal cat recovery names the destination and the original body', () => {
    const text = refusal(analyze(heredoc(25), 'bash', WINDOWS))
    expect(text).toContain('"notes.md"')
    expect(text).toContain('lines 2 through 26')
    expect(text).toContain('final newline')
  })

  test('literal interpreter recovery preserves arguments and stdin', () => {
    const command = heredoc(25).replace('cat > notes.md', 'python -u - input.txt')
    const text = refusal(analyze(command, 'bash', WINDOWS))
    expect(text).toContain('python -u - input.txt < "ABSOLUTE_SCRATCH_PATH"')
    expect(text).toContain('lines 2 through 26')
  })

  test('ambiguous heredocs retain conservative advice', () => {
    for (const command of [
      heredoc(25).replace("<<'EOF'", '<<EOF'),
      heredoc(25).replace('cat > notes.md', 'cat > "$DEST"'),
      heredoc(25) + '\necho next',
      heredoc(25).replace('cat > notes.md', 'python - | cat'),
    ]) {
      const text = refusal(analyze(command, 'bash', WINDOWS))
      expect(text).toContain('instead of guessing a rewrite')
      expect(text).not.toContain('ABSOLUTE_SCRATCH_PATH')
    }
  })

  test('pass off Windows, where the entry does not apply', () => {
    expect(entries(heredoc(25), 'bash', LINUX)).toEqual([])
  })

  test('pass when short, and their body is not read as commands', () => {
    expect(entries(heredoc(5), 'bash', LINUX)).toEqual([])
    expect(entries("cat > x.txt <<'EOF'\npython3 x.py 2>&1 | jq .\nEOF", 'bash', WINDOWS)).toEqual([])
    expect(entries(`git commit -m @'\n${Array.from({ length: 25 }, (_, k) => `line ${k}`).join('\n')}\n'@`, 'powershell', WINDOWS)).toEqual([])
  })

  test('quoted << text is not a heredoc', () => {
    expect(entries(`echo "<<EOF"\n${Array.from({ length: 25 }, (_, k) => `echo ${k}`).join('\n')}`, 'bash', WINDOWS)).toEqual([])
  })
})

describe('Python output on Windows', () => {
  test('gets PYTHONIOENCODING when piped, redirected or captured', () => {
    expect(fixed('python scripts/report.py | head -n 5', 'bash', RAW_PYTHON)).toBe('export PYTHONIOENCODING=utf-8; python scripts/report.py | head -n 5')
    expect(fixed('python scripts/report.py > report.txt', 'bash', RAW_PYTHON)).toBe('export PYTHONIOENCODING=utf-8; python scripts/report.py > report.txt')
    expect(fixed('echo "$(py -3 x.py)"', 'bash', RAW_PYTHON)).toBe('export PYTHONIOENCODING=utf-8; echo "$(py -3 x.py)"')
    expect(fixed('$data = python scripts/report.py', 'powershell', RAW_PYTHON)).toBe("$env:PYTHONIOENCODING = 'utf-8'; $data = python scripts/report.py")
    expect(fixed('python3 x.py 2>&1 | jq .', 'bash', RAW_PYTHON)).toBe('export PYTHONIOENCODING=utf-8; python x.py | jq .')
    expect(entries('py -3 s.py > out.txt', 'bash', RAW_PYTHON)).toEqual(['python-piped-output-cp1252.md'])
    expect(fixed('python s.py | Select-String x', 'powershell', RAW_PYTHON)).toBe("$env:PYTHONIOENCODING = 'utf-8'; python s.py | Select-String x")
    expect(entries('python -V x.py | head', 'bash', RAW_PYTHON)).toEqual(['python-piped-output-cp1252.md'])
    expect(entries('python --version -c "print(1)" | head', 'bash', RAW_PYTHON)).toEqual(['python-piped-output-cp1252.md'])
  })

  test('passes when set, not piped, or not on Windows', () => {
    expect(entries('PYTHONIOENCODING=utf-8 python x.py | head', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries('python x.py', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries('export PYTHONIOENCODING=utf-8; python s.py | head', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries('python -X utf8 s.py | head', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries("$env:PYTHONIOENCODING = 'utf-8'; python s.py | Select-String x", 'powershell', RAW_PYTHON)).toEqual([])
    expect(entries('python s.py 2>&1', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries('python --version | head && py -3 -V | head', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries('command python -V | head', 'bash', RAW_PYTHON)).toEqual([])
    expect(entries('python x.py | head', 'bash', WINDOWS)).toEqual([])
    expect(entries('python x.py | head', 'bash', LINUX)).toEqual([])
  })
})

describe('spellings the rules used to miss', () => {
  test('python3 behind timeout or in quotes is corrected', () => {
    expect(fixed('timeout 5 python3 x.py', 'bash', WINDOWS)).toBe('timeout 5 python x.py')
    expect(fixed('timeout -k 2 10 python3 x.py', 'bash', WINDOWS)).toBe('timeout -k 2 10 python x.py')
    expect(fixed('"python3" x.py', 'bash', WINDOWS)).toBe('"python" x.py')
    expect(fixed("& 'python3' x.py", 'powershell', WINDOWS)).toBe("& 'python' x.py")
    expect(entries('timeout 5 ls python3', 'bash', WINDOWS)).toEqual([])
  })

  test('a pipe that ends a line continues the pipeline', () => {
    expect(fixed('gh api x 2>&1 |\n  jq .', 'bash', WINDOWS)).toBe('gh api x |\n  jq .')
    expect(fixed('gh api x 2>&1 |\r\n  jq .', 'powershell', WINDOWS)).toBe('gh api x |\r\n  jq .')
    expect(entries('gh api x 2>&1 ||\n  jq .', 'bash', WINDOWS)).toEqual([])
    expect(fixed('gh api x 2>&1 |\n\n  jq .', 'bash', WINDOWS)).toBe('gh api x |\n\n  jq .')
    expect(printedFiles('cat a.txt |\n\ncat b.txt', 'bash')).toEqual(printedFiles('cat a.txt | cat b.txt', 'bash'))
  })

  test('-mjson.tool reads JSON and a heredoc body is not the reader', () => {
    expect(entries('gh api x 2>&1 | python -mjson.tool', 'bash', WINDOWS)).toEqual(['stderr-merged-into-json-output.md'])
    expect(entries('python x.py 2>&1 | python \u{1F600} -m json.tool', 'bash', WINDOWS)).toEqual(['stderr-merged-into-json-output.md'])
    expect(entries("python - 2>&1 <<'EOF'\nimport json\njson.loads('{}')\nEOF", 'bash', WINDOWS)).toEqual([])
  })

  test('a backslash before CRLF continues the Bash command', () => {
    expect(fixed('gh api x 2>&1 \\\r\n  | jq .', 'bash', WINDOWS)).toBe('gh api x \\\r\n  | jq .')
  })
})

describe('quoting and comments', () => {
  test('hide text that is not run', () => {
    expect(entries(`git commit -m "fix: python3 2>&1 | jq" && echo '| ConvertFrom-Json'`, 'bash', WINDOWS)).toEqual([])
    expect(entries('ls # python3 x.py 2>&1 | jq .', 'bash', WINDOWS)).toEqual([])
    expect(entries("Write-Output 'python3 x.py' # python3", 'powershell', WINDOWS)).toEqual([])
  })
})

describe('the marker and the refusal', () => {
  test('the marker lets a command through unchanged', () => {
    expect(analyze(`python3 x.py ${MARKER}`, 'bash', WINDOWS)).toEqual({ findings: [] })
    expect(analyze(`$v = python3 -V ${MARKER}`, 'powershell', WINDOWS)).toEqual({ findings: [] })
  })

  test('the marker counts only in a comment', () => {
    expect(entries(`python3 x.py "${MARKER}"`, 'bash', WINDOWS)).toEqual(['windows-python3-store-alias.md'])
  })

  test('the refusal asks for a line comment', () => {
    expect(refusal(analyze('python3 x.py', 'bash', WINDOWS))).toContain(`add the line comment \`${MARKER}\``)
  })

  test('the refusal cites the entry, the corrected command and the marker', () => {
    const text = refusal(analyze('python3 x.py', 'bash', WINDOWS))
    expect(text).toContain('common-problems/windows-python3-store-alias.md')
    expect(text).toContain('Corrected command:\npython x.py')
    expect(text).toContain(MARKER)
  })
})

describe('git worktree remove through a link', () => {
  const ENTRY = 'git-worktree-remove-follows-junction.md'
  const links = (...paths: string[]): Facts => ({ ...WINDOWS, worktreeLinks: Object.fromEntries(paths.map(path => [path, ['C:/wt/a/node_modules', 'C:/wt/a/server/api/node_modules']])) })

  test('the worktrees a removal names are found through options, cd and quotes', () => {
    expect(removedWorktrees('git worktree remove ../wt', 'bash')).toEqual(['../wt'])
    expect(removedWorktrees('git worktree remove --force "C:/wt/a"', 'bash')).toEqual(['C:/wt/a'])
    expect(removedWorktrees('git -C /c/repo worktree remove -f wt', 'bash')).toEqual(['/c/repo/wt'])
    expect(removedWorktrees('cd /c/repo && git -c core.x=1 worktree remove wt', 'bash')).toEqual(['/c/repo/wt'])
    expect(removedWorktrees('git.exe worktree remove wt; git worktree remove wt', 'powershell')).toEqual(['wt'])
    expect(removedWorktrees('git worktree remove a b', 'bash')).toEqual(['a', 'b'])
  })

  test('Set-Location, its aliases and pushd move the folder too, in any case', () => {
    for (const move of ['Set-Location C:/repo', 'set-location -Path C:/repo', 'SL -LiteralPath "C:/repo"', 'chdir C:/repo', 'CD C:/repo', 'pushd C:/repo', 'Push-Location C:/repo']) {
      expect(removedWorktrees(`${move}; git worktree remove ../wt`, 'powershell')).toEqual(['C:/repo/../wt'])
    }
    expect(removedWorktrees('pushd /c/repo && git worktree remove ../wt', 'bash')).toEqual(['/c/repo/../wt'])
    expect(removedWorktrees('pushd C:/repo; popd; git worktree remove wt', 'powershell')).toEqual(['wt'])
    expect(removedWorktrees('cd C:/a; Push-Location C:/b; Pop-Location; git worktree remove wt', 'powershell')).toEqual(['C:/a/wt'])
    expect(removedWorktrees('Set-Location C:/repo -ErrorAction Stop -PassThru; git worktree remove wt', 'powershell')).toEqual(['C:/repo/wt'])
    for (const options of ['-ErrorAction:Stop', '-ea SilentlyContinue -ev err', '-Verbose:$false -OutVariable:o', '-wv w -pv p']) {
      expect(removedWorktrees(`Set-Location C:/repo ${options}; git worktree remove wt`, 'powershell')).toEqual(['C:/repo/wt'])
    }
    for (const options of ['-P', '-L', '-Pe', '-P --']) {
      expect(removedWorktrees(`cd ${options} /c/repo && git worktree remove wt`, 'bash')).toEqual(['/c/repo/wt'])
    }
    expect(removedWorktrees('cd /c/a && pushd -n /c/b && git worktree remove wt', 'bash')).toEqual([])
    expect(removedWorktrees('cd C:/a; Push-Location; cd C:/b; Pop-Location; git worktree remove wt', 'powershell')).toEqual(['C:/a/wt'])
    expect(removedWorktrees('cd /c/a && pushd && git worktree remove wt', 'bash')).toEqual([])
  })

  test('a folder change these rules cannot follow leaves the folder unknown, but an absolute path is still named', () => {
    for (const move of ['Set-Location -Stack x C:/repo', 'Set-Location', 'Set-Location -', 'popd', 'Pop-Location -StackName s', 'pushd C:/repo; popd; popd', 'Set-Location $env:R', 'Set-Location -Path:C:/repo']) {
      expect(removedWorktrees(`${move}; git worktree remove wt`, 'powershell')).toEqual([])
      expect(removedWorktrees(`${move}; git worktree remove C:/wt/a`, 'powershell')).toEqual(['C:/wt/a'])
      expect(removedWorktrees(`${move}; git -C C:/repo worktree remove wt`, 'powershell')).toEqual(['C:/repo/wt'])
    }
    expect(removedWorktrees('pushd $repo; git worktree remove C:/wt/a; popd', 'powershell')).toEqual(['C:/wt/a'])
    expect(removedWorktrees('sl $repo; git -C C:/repo worktree remove C:/wt/a', 'powershell')).toEqual(['C:/wt/a'])
    expect(removedWorktrees('popd; git worktree remove /c/wt/a', 'bash')).toEqual(['/c/wt/a'])
    expect(removedWorktrees('cd "$R" && git worktree remove /c/wt/a', 'bash')).toEqual(['/c/wt/a'])
    expect(removedWorktrees('git -C "$R" worktree remove /c/wt/a', 'bash')).toEqual(['/c/wt/a'])
    expect(removedWorktrees('cd -- /c/repo && git worktree remove ../wt', 'bash')).toEqual(['/c/repo/../wt'])
    expect(removedWorktrees('cd "$R" && cd /c/repo && git worktree remove wt', 'bash')).toEqual(['/c/repo/wt'])
  })

  test('other worktree commands and computed paths name nothing', () => {
    for (const command of ['git worktree list', 'git worktree add ../wt', 'git worktree prune', 'git worktree remove "$WT"', 'git -C "$R" worktree remove wt', 'cd "$R" && git worktree remove wt', 'git branch -d x', 'echo git worktree remove wt', "git commit -m 'git worktree remove wt'"]) {
      expect(removedWorktrees(command, 'bash')).toEqual([])
    }
  })

  test('a worktree with an outside link is refused, with the link deletions and no corrected command', () => {
    const report = analyze('git worktree remove ../wt', 'bash', links('../wt'))
    expect(report.findings.map(f => f.entry)).toEqual([ENTRY])
    expect(report.fixed).toBeUndefined()
    const text = refusal(report)
    expect(text).toContain('cmd //c rmdir "C:\\wt\\a\\node_modules"')
    expect(text).toContain('cmd //c rmdir "C:\\wt\\a\\server\\api\\node_modules"')
    expect(text).toContain('never recursively')
    expect(text).toContain('then run the same `git worktree remove` again')
  })

  test('PowerShell gets the cmd /c form, and --force changes nothing', () => {
    const command = 'git worktree remove --force ../wt'
    expect(entries(command, 'powershell', links('../wt'))).toEqual([ENTRY])
    expect(refusal(analyze(command, 'powershell', links('../wt')))).toContain('cmd /c rmdir "C:\\wt\\a\\node_modules"')
  })

  test('a long list of links is cut', () => {
    const many = Array.from({ length: 13 }, (_, k) => `C:/wt/p${k}/node_modules`)
    const text = refusal(analyze('git worktree remove wt', 'bash', { ...WINDOWS, worktreeLinks: { wt: many } }))
    expect(text).toContain('13 link(s)')
    expect(text).toContain('...and 3 more link(s)')
  })

  test('a cut walk adds the time-limit warning only for a worktree it cut', () => {
    const cut = refusal(analyze('git worktree remove ../wt', 'bash', { ...links('../wt'), worktreeCut: ['../wt'] }))
    expect(cut).toContain('stopped at its time limit')
    expect(cut).toContain('-Attributes ReparsePoint')
    expect(refusal(analyze('git worktree remove ../wt', 'bash', { ...links('../wt'), worktreeCut: ['../other'] }))).not.toContain('time limit')
    expect(refusal(analyze('git worktree remove ../wt', 'bash', links('../wt')))).not.toContain('time limit')
  })

  test('the advice tells a tracked symbolic link from a dependency link', () => {
    const text = refusal(analyze('git worktree remove ../wt', 'bash', links('../wt')))
    expect(text).toContain('mode 120000, not junctions) are left out of this list')
    expect(text).toContain('once only such tracked links remain listed, rerun the removal')
  })

  test('the more-links line offers the listing command of the refused shell', () => {
    const many = Array.from({ length: 13 }, (_, k) => `C:/wt/p${k}/node_modules`)
    expect(refusal(analyze('git worktree remove wt', 'bash', { ...WINDOWS, worktreeLinks: { wt: many } }))).toContain('3 more link(s): list them with `powershell -NoProfile')
    expect(refusal(analyze('git worktree remove wt', 'powershell', { ...WINDOWS, worktreeLinks: { wt: many } }))).toContain('3 more link(s): list them with `Get-ChildItem')
  })

  test('the cut-walk listing command works from Bash and from PowerShell', () => {
    const facts = { ...links('../wt'), worktreeCut: ['../wt'] }
    expect(refusal(analyze('git worktree remove ../wt', 'bash', facts))).toContain('powershell -NoProfile -Command "Get-ChildItem')
    expect(refusal(analyze('git worktree remove ../wt', 'powershell', facts))).toContain('list them with `Get-ChildItem')
  })

  test('no outside link, another system, another worktree, an unread walk or the marker lets it run', () => {
    expect(entries('git worktree remove ../wt', 'bash', WINDOWS)).toEqual([])
    expect(entries('git worktree remove ../wt', 'bash', { ...WINDOWS, worktreeLinks: { '../wt': [] } })).toEqual([])
    expect(entries('git worktree remove ../wt', 'bash', { ...LINUX, worktreeLinks: { '../wt': ['/x/node_modules'] } })).toEqual([])
    expect(entries('git worktree remove ../other', 'bash', links('../wt'))).toEqual([])
    expect(entries(`git worktree remove ../wt ${MARKER}`, 'bash', links('../wt'))).toEqual([])
  })
})
