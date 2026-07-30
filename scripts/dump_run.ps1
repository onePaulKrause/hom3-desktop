# Dump a run's full transcript to a text file.
# Usage: .\scripts\dump_run.ps1 <run_id>
# Output: data\run_<id>.txt

param([string]$RunId)

if (-not $RunId) {
    Write-Host "Usage: .\scripts\dump_run.ps1 <run_id>" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "Available runs:" -ForegroundColor Cyan
    & .\.venv\Scripts\python.exe -c "
import sqlite3, json
c = sqlite3.connect('data/ops.db')
c.row_factory = sqlite3.Row
rows = c.execute('SELECT s.id, s.name, s.status, s.started_at, rm.final_answer IS NOT NULL as has_answer FROM sessions s LEFT JOIN runs_meta rm ON s.id = rm.id ORDER BY s.started_at DESC LIMIT 15').fetchall()
for r in rows:
    fa = 'Y' if r['has_answer'] else 'N'
    print(f'  {r[""id""]:>14}  {r[""status""]:>12}  ans:{fa}  {r[""started_at""][:16]}  {r[""name""]}')
"
    exit 0
}

$outFile = "data\run_$RunId.txt"

& .\.venv\Scripts\python.exe -c "
import sqlite3, json, sys
c = sqlite3.connect('data/ops.db')
c.row_factory = sqlite3.Row

s = c.execute('SELECT * FROM sessions WHERE id=?', ('$RunId',)).fetchone()
if not s:
    print('Run not found: $RunId')
    sys.exit(1)

rm = c.execute('SELECT * FROM runs_meta WHERE id=?', ('$RunId',)).fetchone()

out = []
out.append(f'RUN: {s[""name""]} ({s[""id""]})')
out.append(f'Status: {s[""status""]}')
out.append(f'Started: {s[""started_at""]}')
out.append(f'Tokens: {s[""tokens_used""]}  Cost: \${s[""cost_usd""]:.4f}')
if rm:
    out.append(f'Team: {rm[""team_id""]}  Turns: {rm[""turn""]}')
    out.append(f'Project: {rm[""project_id""]}')
out.append(f'Goal: {s[""goal""]}')
out.append('')
out.append('=' * 70)

if rm and rm['transcript_json']:
    transcript = json.loads(rm['transcript_json'])
    for t in transcript:
        out.append(f'')
        out.append(f'[{t[""speaker""]}]')
        out.append(t['text'])
        out.append('-' * 40)

if rm and rm['final_answer']:
    out.append('')
    out.append('=' * 70)
    out.append('FINAL ANSWER')
    out.append('=' * 70)
    out.append(rm['final_answer'])

text = '\n'.join(out)
with open('$outFile', 'w', encoding='utf-8') as f:
    f.write(text)
print(f'Dumped to $outFile ({len(out)} lines)')
"

if (Test-Path $outFile) {
    Write-Host "Saved: $outFile" -ForegroundColor Green
    Write-Host "Open with: notepad $outFile" -ForegroundColor Cyan
}
