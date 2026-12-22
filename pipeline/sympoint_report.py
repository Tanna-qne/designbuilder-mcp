"""Offline review sheet for the fixed 29-drawing paired comparison."""
import sys
from collections import Counter
from html import escape
from pathlib import Path

from sympoint_compare import read

NAMES = ('單扇門 雙扇門 推拉門 摺疊門 旋轉門 捲門 窗 凸窗 百葉窗 開口符號 '
         '沙發 床 椅子 桌子 電視櫃 衣櫃 櫥櫃 瓦斯爐 水槽 冰箱 空調 淋浴 浴缸 洗衣機 '
         '蹲廁 小便斗 馬桶 樓梯 電梯 電扶梯 排椅 停車位 牆 幕牆 欄杆').split()
KINDS = dict(wall='牆', furniture='家具', dimension='尺寸')
METHODS = dict(v3='LoRA v3', mixed3='v3 ＋ 幾何', v4='LoRA v4', mixed='v4 ＋ 幾何',
               sym='SymPoint V2 雙視窗', wide='SymPoint V2 寬視窗', pair='平行線即牆',
               mixed_keep='v4 ＋ 幾何 ＋ 家具排除 *', pair_keep='平行線 ＋ 家具排除 *')


def draw(root, rec):
    name = rec['name']
    args = read(root/'wide'/(name+'_s2.json'))['args']
    if len(args)!=rec['n'] or not all(0<=i<len(args) for i in rec['target']):
        raise ValueError('Inconsistent wide preview')
    def line(i):
        x,y,_,_,_,_,a,b = args[i]
        return f'M{x:.3f},{y:.3f}L{a:.3f},{b:.3f}'
    black = ''.join(map(line, range(len(args))))
    orange = ''.join(map(line, rec['target']))
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 140 140" fill="none">'
           f'<path stroke="#294057" stroke-width=".23" d="{black}"/>'
           f'<path stroke="#e54a15" stroke-width="1.1" d="{orange}"/></svg>')
    (root/'wide'/(name+'.svg')).write_text(svg, encoding='utf8')


def label(r, key):
    return '牆' if r[key] else '非牆'


def render(root):
    rset = read(root/'paired.json')
    m = read(root/'metrics.json')
    wide = {w['probe']:w for w in read(root/'wide/manifest.json')}
    if (m['n'],m['drawings'],m['windows'])!=(203,29,406) or set(wide)!={r['file'] for r in rset}:
        raise ValueError('Expected all real probes, matching windows and the extra scale run')
    head = """<!doctype html><html lang=zh-Hant><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>29 張 CAD｜牆線判斷</title>
<style>
body{background:#f2f5f7;color:#20364b;font:16px/1.55 system-ui,sans-serif;margin:3vw auto;max-width:1100px;padding:0 3vw}
header,details,section{background:white;border-radius:14px;padding:15px 22px;margin:12px 0}
h1,h2,p{margin:.45em 0}h1{font-size:clamp(24px,4vw,36px)}
small,a,strong{color:#006857}table{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}
td,th{padding:8px;text-align:right;border-bottom:1px solid #dee5eb}td:first-child,th:first-child{text-align:left}
tr.mark{background:#e1f5ee}summary,button{cursor:pointer}
button{background:#fff;border:1px solid #9eb3c0;color:#254457;border-radius:20px;padding:7px 12px;margin:4px}
button[aria-pressed=true]{background:#15584f;color:white}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));gap:12px}
img{width:100%;height:240px;object-fit:contain}summary{overflow-wrap:anywhere}
</style><header><small>本機實驗　／　29 張圖　／　203 個線段候選</small>
<h1>哪些線可以當成牆？</h1>
<p>同一位置對比第四輪 LoRA 線稿與 SymPoint V2 向量視窗。標準來自圖層名稱，沒有逐題人工確認。家具及尺寸欄只要求排除牆，辨對原類別另計。</p>
<div style="overflow:auto"><table><tr><th>方法</th><th>牆 /84</th><th>排除家具 /85</th><th>排除尺寸 /34</th>
<th>合計 /203</th><th>平行線 /129</th><th>逐圖平均</th></tr>"""
    parts = [head]
    for key,name in METHODS.items():
        v = m['methods'][key]
        css = 'mark' if key in ('sym','mixed') else ''
        parts.append(f'<tr class="{css}"><td>{name}</td>' + ''.join(
            f'<td>{v[x]}</td>' for x in ('wall','furniture','dimension','total','parallel'))
            + f'<td>{v["macro"]:.1%}</td></tr>')
    parts.append(f"""</table></div>
<p>SymPoint V2 與 v4 加幾何按圖比較，勝、平、負依序為 {' ／ '.join(map(str,m['win_tie_loss']['mixed']))}。
全部 74 個單線候選都是負例，平行線規則佔了取樣優勢。這些數字不能推算整張圖的建模成功率。</p>
<p>模型把 85 個家具中的 {m['category']['furniture']} 個分到家具類，把 {m['category']['hist']['furniture'].get('31',0)} 個分到停車位。
寬視窗辨出 {m['wide_category']['furniture']} 個家具。模型沒有尺寸線類別。</p>
<p>* 看到結果後再試的規則。若寬視窗判成家具，就把原有牆判斷改為非牆。仍需新圖驗證。</p>
<a href="metrics.json">統計</a>　<a href="paired.json">逐題結果</a>　<a href="classes.json">逐線類別</a></header>
<h2>核對線稿與周圍圖元</h2>
<p>橘線只用於指出位置。點圖可放大，寬視窗採單一中心，202 題擴至三倍，1 題維持原寬。</p>""")
    filters = dict(all='全部', parallel='平行線', disagree='與 v4 混合不同', miss='SymPoint 漏牆',
                   help='家具排除修正', harm='家具排除誤刪', parking='家具判成停車位')
    counts = Counter()
    cards = []
    for r in rset:
        rec = wide[r['file']]
        draw(root, rec)
        number = rec['name']
        tags = ['all',r['method']]
        if r['mixed']!=r['sym']:
            tags.append('disagree')
        if r['weak_label'] and not r['sym']:
            tags.append('miss')
        if r['mixed']!=r['mixed_keep']:
            tags.append('harm' if r['weak_label'] else 'help')
        if r['kind']=='furniture' and r['category']==31:
            tags.append('parking')
        counts.update(tags)
        caption = f"{number}　{escape(r['drawing'])}　圖層推定{KINDS[r['kind']]}　／　SymPoint 判{NAMES[r['category']]}　／　v4 混合判{label(r,'mixed')}"
        images = [(f"../pilot4/real/{r['file']}", 'LoRA 線稿'),
                  (f'../context5/preview/{number}a.svg', '左視窗'),
                  (f'../context5/preview/{number}b.svg', '右視窗'),
                  (f'wide/{number}.svg', '額外寬視窗')]
        gallery = []
        for path,title in images:
            if not (root/path).is_file():
                raise FileNotFoundError(path)
            gallery.append(f'<a href="{path}" target="_blank">{title}<img loading="lazy" alt="{title}" src="{path}"></a>')
        cards.append(f"""<details data-groups="{' '.join(tags)}"><summary>{caption}</summary>
<p>{escape(r['source'])}　圖層 {escape(r['layer'])}　{'平行線' if r['pair'] else '單線'}</p>
<div class="grid">{''.join(gallery)}</div>
<p>兩個視窗各判為 {NAMES[r['windows'][0]]}、{NAMES[r['windows'][1]]}。寬視窗判為 {NAMES[r['wide_category']]}。
LoRA v3 判為 {label(r,'v3')}，v4 判為 {label(r,'v4')}，v4 混合加家具排除判為 {label(r,'mixed_keep')}。</p></details>""")
    for key, title in filters.items():
        pressed = 'true' if key=='all' else 'false'
        parts.append(f'<button data-key="{key}" aria-pressed="{pressed}">{title} {counts[key]}</button>')
    parts.extend(cards)
    parts.append("""<script>
for (const button of document.querySelectorAll('button')) {
  button.onclick = () => {
    for (const b of document.querySelectorAll('button')) b.setAttribute('aria-pressed', b === button)
    for (const card of document.querySelectorAll('details')) {
      card.hidden = !card.dataset.groups.split(' ').includes(button.dataset.key)
    }
  }
}
</script></html>""")
    (root/'index.html').write_text('\n'.join(parts), encoding='utf8')
    print(counts)


if __name__ == '__main__':
    render(Path(sys.argv[1]))