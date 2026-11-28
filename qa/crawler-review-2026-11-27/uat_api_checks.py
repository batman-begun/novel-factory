"""HTTP UAT against isolated harness; run before flaky-origin recovery scenario."""
import json
from pathlib import Path
import time
import urllib.error
import urllib.request
from openpyxl import load_workbook

BASE='http://127.0.0.1:18870';OUT=Path(__file__).parent
results=[]
def req(path,body=None):
    request=urllib.request.Request(BASE+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(request,timeout=10) as r:
        data=r.read()
        return json.loads(data) if 'json' in r.headers.get('Content-Type','') else data

def wait(jid):
    for _ in range(200):
        j=req('/api/jobs/'+jid)
        if j['state'] in ('done','failed','cancelled'):return j
        time.sleep(.1)
    raise RuntimeError('timeout '+jid)

def crawl(url):return wait(req('/api/jobs',{'url':url})['id'])

def record(name,ok,evidence):
    results.append({'scenario':name,'pass':ok,'evidence':evidence})
    print(name,'PASS' if ok else 'FAIL',str(evidence)[:450],flush=True)

j=crawl('http://127.0.0.1:18871/book/locked')
record('UAT06_paywall_not_story',j['state']!='done',{'job':j['id'],'state':j['state'],'chapters':j['chapters']})
if j.get('xlsx_path'):
    qa=json.loads(Path(j['xlsx_path']).with_name('qa.json').read_text())
    (OUT/'uat-paywall-qa.json').write_text(json.dumps(qa,ensure_ascii=False,indent=2))
j=crawl('http://localhost:18871/single')
record('UAT07_single_reader_not_full_book',j['state']!='done',{'job':j['id'],'state':j['state'],'chapters':j['chapters'],'template':j['template']})
normal=next(j for j in req('/api/jobs') if j['url'].endswith('/normal'))
file=req('/api/jobs/'+normal['id']+'/download');p=OUT/'downloaded-normal.xlsx';p.write_bytes(file)
w=load_workbook(p,read_only=True);valid=w['chapters'].max_row==7 and w['blocks'].max_row>1
record('UAT03_download_reopens',valid,{'bytes':len(file),'sheets':w.sheetnames,'chapters':w['chapters'].max_row-1});w.close()
j=req('/api/jobs',{'url':'http://127.0.0.1:18871/book/cancelled','autostart':False})
req('/api/jobs/'+j['id']+'/cancel',{})
record('UAT05_cancel',req('/api/jobs/'+j['id'])['state']=='cancelled',{'job':j['id']})
# Control API validation; no network for invalid string when autostart=False.
try:
    j=req('/api/jobs',{'url':'this is not a URL','autostart':False})
    record('UAT11_invalid_url_rejected',False,{'accepted':j['url'],'state':j['state']})
except urllib.error.HTTPError as e:record('UAT11_invalid_url_rejected',e.code==422,{'status':e.code})
# Timeout/circuit failure and user-initiated resume after origin recovery.
j=crawl('http://127.0.0.1:18871/book/flaky')
with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:18871/control/recover',data=b'')) as r:r.read()
req('/api/jobs/'+j['id']+'/resume',{})
j=wait(j['id'])
record('UAT08_reconnect_resume_after_recovery',j['state']=='done',{'job':j['id'],'state':j['state'],'pages_done':j['pages_done'],'pages_total':j['pages_total'],'error':j['error']})
# Existing jobs remain in DB, but only latest 50 are exposed or deduplicated.
old=req('/api/jobs',{'url':'http://origin.invalid/old-paused','autostart':False});req('/api/jobs/'+old['id']+'/pause',{})
for i in range(51):
    dummy=req('/api/jobs',{'url':'http://origin.invalid/dummy-'+str(i),'autostart':False})
    req('/api/jobs/'+dummy['id']+'/cancel',{})
listed=req('/api/jobs');again=req('/api/jobs',{'url':old['url'],'autostart':False})
record('UAT12_old_active_job_visible_and_deduplicated',any(j['id']==old['id'] for j in listed) and again['id']==old['id'],{'old_job':old['id'],'listed_count':len(listed),'old_visible':any(j['id']==old['id'] for j in listed),'new_job':again['id']})
(OUT/'uat-api-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2))
