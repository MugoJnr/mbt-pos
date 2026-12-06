import json, collections, sys, os
sys.path.insert(0,'tools')
from findings_data import F
REM=json.load(open('tools/remediation.json')) if os.path.exists('tools/remediation.json') else {}
ORDER=['Critical','High','Medium','Low','Info']
F.sort(key=lambda f:(ORDER.index(f['sev']), f['id']))
os.makedirs('findings',exist_ok=True)
def rem_md(i):
    r=REM.get(i)
    if not r: return ''
    return ("\n**Remediation (branch security/authz-hardening)**\n- Status: "+r['status']+"\n- Commit(s): "+', '.join(r['commits'])
            +"\n- Test(s): "+'; '.join(r['tests'])+"\n- Note: "+r['note']+"\n- Detail: see REMEDIATION_LOG.md\n")
for f in F:
    md=f"""# {f['id']} - {f['title']}

| Field | Value |
|---|---|
| **ID** | {f['id']} |
| **Severity** | {f['sev']} |
| **CVSS 4.0 (indicative)** | `{f['cvss']}` |
| **Status** | {REM.get(f['id'],{}).get('status') or f['status']} |
| **Component** | {f['comp']} |
| **Fix effort** | {f['effort']} |

**File:line**
{f['loc']}

**Attacker privileges required**
{f['priv']}

**Preconditions**
{f['pre']}

**Root cause**
{f['root']}

**Evidence** (secret values redacted; none were needed)
{f['ev']}

**Business impact**
{f['impact']}

**Recommended fix**
{f['fix']}

**Regression-test note**
{f['test']}
{rem_md(f['id'])}"""
    open(f"findings/{f['id']}.md",'w').write(md)
c=collections.Counter(f['sev'] for f in F)
reg="# MBT POS - Findings Register\n\nScope: static/code-level review of the local QA copy (`/workspace/mbt-pos-audit/src/mbt-pos`), 2026-11-28 (Africa/Nairobi). No live system, no live licence, no real customer data touched. **This register does not claim the system is secure**; absence of a finding means 'not found by this static pass'.\n\nStatus legend: Confirmed / Suspected / Config weakness / Info / False positive. 'Confirmed (static)' = proven by reading the code path, not yet exercised dynamically. CVSS vectors are indicative (v4.0) and under-weight licence/entitlement fraud, so Severity is a business rating.\n\n## Counts\n\n"
reg+="| Severity | Count |\n|---|---|\n"+"".join(f"| {s} | {c.get(s,0)} |\n" for s in ORDER)+f"| **Total** | {len(F)} |\n\n## Register\n\n| ID | Severity | Status | Effort | Title | Component | Detail | Fix commit | Regression test |\n|---|---|---|---|---|---|---|---|---|\n"
for f in F:
    reg+=f"| {f['id']} | {f['sev']} | {REM[f['id']]['status'] if f['id'] in REM else f['status'].split(' (')[0].split(';')[0]} | {f['effort']} | {f['title']} | {f['comp']} | [findings/{f['id']}.md](findings/{f['id']}.md) | {', '.join(REM.get(f['id'],{}).get('commits',[])) or '-'} | {'; '.join(t.split(' (')[0] for t in REM.get(f['id'],{}).get('tests',[])[:1]) if f['id'] in REM and f['id']!='MBT-021' else '-'} |\n"
reg+="\n## Effort split\n\n"
for e in ['quick','quick+design','design','n/a']:
    ids=[f['id'] for f in F if f['effort']==e]
    reg+=f"- **{e}**: {', '.join(ids)}\n"
reg+="\n## Positive observations (controls that worked as designed)\n\n- Daraja STK callback never settles a sale; settlement needs a Safaricom status query + exact amount + unique receipt (mpesa_service.py, mpesa_daraja.py).\n- Most high-risk operations enforce roles in the shared APIClient domain layer (`has_permission` in adjust_stock, execute_approval, restock, void requests), not only in the UI.\n- Audit table has DB-level BEFORE UPDATE/DELETE triggers; restock revisions likewise.\n- Local web sessions are revocable (`sid`/web_sessions) and bound to the shop instance claim.\n- Restock documents use html.escape; security headers (CSP, HSTS-on-https, nosniff) and a CORS allow-list are set; Flask binds 127.0.0.1 by default.\n- Daraja credentials are DPAPI-protected and never returned by the API; cloud tokens in cloud_identity.json are DPAPI-protected.\n- Emergency recovery uses HMAC-bound, time-boxed, lock-out-protected codes.\n- Gitleaks (66 commits + worktree): only 3 distinct test-fixture hits, no real secrets; no service_role key or JWT in source or in the dist-3174 bundle.\n"
open('findings_register.md','w').write(reg)
print(c, len(F))
