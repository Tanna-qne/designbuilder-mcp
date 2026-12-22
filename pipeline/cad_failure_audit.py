"""Compare failure stages and CAD evidence without treating generated rooms as truth."""
import csv
import json
import re
from collections import Counter
from pathlib import Path

LABELS = {
    'walls':'牆線無法定位', 'mixed':'混層房名分離不足', 'closure':'牆線未圍合',
    'sheet':'同圖多張平面', 'boundary':'邊界重建或補償失敗', 'outline':'房間輪廓歧義或不合規',
    'scale':'比例依據不足', 'unknown':'待檢查新錯誤'
}
ACTIONS = {
    'walls':'先分辨底圖與機電線，再看平行牆線和圖塊。核實候選層後再圍合。',
    'mixed':'先分離圖框、家具和房名。用圖上已知尺寸核對封口尺度，避免硬湊三間。',
    'closure':'核對門洞位置、牆線斷點與單位。先查缺口，再局部補線。',
    'sheet':'先拆出平面、剖面和立面，再按樓梯或柱網核對對齊。',
    'boundary':'逐室比較補償前後的幾何，查狹縫、碎片及牆線匹配。',
    'outline':'檢查外框、多層重疊和曲線，保留原輪廓供回查。',
    'scale':'以兩個已知尺寸核對比例。','unknown':'回查原始診斷。'
}

def stage(note):
    for key, pattern in (
        ('walls',r'未找到可分辨的牆線|No walls detected'),
        ('mixed','混合圖層無法分離'), ('closure','牆線未圍合|No enclosed rooms'),
        ('sheet','同图多张平面'), ('scale','无可靠单位'),
        ('boundary','boundary reconstruction|stroke compensation|split or lost during wall matching'),
        ('outline','多组疑似房间图层|单一轮廓包含过多名称|轮廓相互重叠|曲边或倾斜轮廓')
    ):
        if re.search(pattern,note,re.I):
            return key
    return 'unknown'

def features(layers):
    linear=[l for l in layers if l.get('linework')]
    total=sum(l['linework'] for l in linear)
    top=max(linear,key=lambda l:l['linework'],default={})
    share=top.get('linework',0)/max(total,1)
    def has(pattern):
        return any(re.search(pattern,l['layer'],re.I) for l in layers)
    return {
        'top_layer':top.get('layer',''), 'n_linear':total,
        'share':round(share,4), 'dominant':share>=.8,
        'zero':top.get('layer')=='0', 'few':len(linear)<=2 and total>0,
        'named_wall':any(l['role']=='wall' for l in linear),
        'pdf':has(r'^PDF[_ -]'),
        'services':has(r'WIRING|CONDUIT|ELEC|ELETRO|TOMADAS|LIGHT LOAD|HEAVY LOAD|電氣|电气|KUVVETL'),
        'text':any(l.get('TEXT') or l.get('MTEXT') for l in layers),
        'terms':any(l.get('room_terms',0)>=3 for l in layers)
    }

def csvfile(path,rows):
    with Path(path).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        for row in rows:
            w.writerow({k:("'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v)
                        for k,v in row.items()})

def audit(root,folder):
    data=json.loads((root/'release/results.json').read_text('utf8'))
    result=[]
    for r in data:
        if r['group'] not in ('100','20'):
            continue
        key=r['id']
        facts=json.loads((folder/'evidence'/f'{key}.json').read_text('utf8'))
        if facts['id']!=key:
            raise ValueError(key)
        why=stage(r['note']) if r['after']=='停止' else ''
        result.append(dict(id=key,group=r['group'],phase=r['phase'],status=r['after'],
                           stage=why,reason=LABELS.get(why,''),**features(facts['layers']),
                           note=r['note'],action=ACTIONS.get(why,''),source=r['url']))
    return result

if __name__=='__main__':
    import sys
    rows=audit(Path(sys.argv[1]),Path(sys.argv[2]))
    cases=[r for r in rows if r['group']=='100']
    bad=[r for r in cases if r['stage']]
    print(Counter(r['stage'] for r in bad))
    for name in ['停止','3D','2D','walls','mixed','closure','sheet','boundary','outline','scale']:
        group=[r for r in cases if name in (r['status'],r['stage'])]
        print(name,len(group),{k:sum(r[k] for r in group) for k in ('few','zero','dominant','named_wall','pdf','services','text','terms')})
    print('wall stage',[(r['id'],r['top_layer'],r['share']) for r in bad if r['stage']=='walls'])
