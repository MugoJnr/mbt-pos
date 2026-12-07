"""Enumerate Flask routes statically (AST) and flag auth/role markers. Output JSON + markdown."""
import ast, sys, json, re, os
ROOT='/workspace/mbt-pos-audit/src/mbt-pos'
FILES=['backend/app.py','web/web_routes.py','backend/mpesa_routes.py','backend/restock_http.py','backend/issues_routes.py','serve_unified_5052.py','serve_react_5051.py']
AUTH=['token_required','admin_required']
ROLE=['_perm(','_shop_can(','_user_can(','_role_is(','_known_shop_role','has_permission','_actor_role','_is_platform_admin','_authorize_license','_analytics_authorize','_can_view_license_details','is_shop_admin_role','is_superadmin_role',"get('role')","['role']",'_require_','_can(','can_assign_role','_tab_open','sees_product_cost','_receipts_tab_allowed','_web_superadmin_pin','_sees_shop']
SHOP=['shop_id','org_id','organization_id','shop_instance_id','license_id']
rows=[]
def seg(src,node): return ast.get_source_segment(src,node) or ''
for rel in FILES:
    p=os.path.join(ROOT,rel)
    if not os.path.exists(p): continue
    src=open(p,encoding='utf-8-sig',errors='ignore').read()
    tree=ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if isinstance(d,ast.Call) and isinstance(d.func,ast.Attribute) and d.func.attr in ('route','get','post','put','delete','patch','websocket','add_url_rule') and d.args:
                    a=d.args[0]
                    if isinstance(a,ast.Constant) and isinstance(a.value,str):
                        methods=['GET']
                        for kw in d.keywords:
                            if kw.arg=='methods':
                                try: methods=ast.literal_eval(kw.value)
                                except Exception: methods=['?']
                        if d.func.attr in ('get','post','put','delete','patch'): methods=[d.func.attr.upper()]
                        decos=[seg(src,x) for x in node.decorator_list]
                        body=seg(src,node)
                        deco_auth=[x for x in AUTH if any(x in dd for dd in decos)]
                        inner_auth=[x for x in AUTH if x in body]
                        roles=sorted({r for r in ROLE if r in body})
                        shops=sorted({r for r in SHOP if r in body})
                        rows.append(dict(file=rel,line=node.lineno,func=node.name,path=a.value,methods=methods,
                            auth=('decorator:'+','.join(deco_auth)) if deco_auth else (('inner:'+','.join(inner_auth)) if inner_auth else 'NONE-DETECTED'),
                            role_markers=roles,shop_markers=shops,len=node.end_lineno-node.lineno+1))
json.dump(rows,open('/workspace/mbt-pos-audit/SECURITY/raw/routes.json','w'),indent=1)
print(len(rows))
from collections import Counter
print(Counter(r['file'] for r in rows))
print(Counter(r['auth'].split(':')[0] for r in rows))
