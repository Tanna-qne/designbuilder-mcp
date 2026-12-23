"""Local, single-worker inbox for millimetre DWG/DXF sheet review."""
import argparse
from contextlib import contextmanager
import hashlib
from html import escape
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from cad_t3_text import original_path

PIPELINE = Path(__file__).resolve().parent
TYPES = {'.dwg', '.dxf'}


def publish(path, content):
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + '.part')
    tmp.write_text(content, encoding='utf8')
    tmp.replace(path)


@contextmanager
def exclusive(path):
    # The OS releases the lock even after a crash.
    with path.open('a+b') as handle:
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def stamp(path):
    st = path.stat()
    peer = original_path(path)
    sibling = peer.stat() if peer else None
    return (st.st_size, st.st_mtime_ns, st.st_ino,
            (sibling.st_size,sibling.st_mtime_ns,sibling.st_ino) if sibling else None)


def summarize(report):
    info = report['compatibility']
    views = [v for v in report['views'] if v.get('file')]
    if info['blocked']:
        return '待轉 T3', report['skipped']
    bases = [v for v in report.get('underlays',[]) if v.get('file')]
    if not views and bases:
        return '已提取局部底圖', (f'找到 {len(bases)} 塊有牆線和門窗的底圖。'
                           '樓層或專業版本尚待核實，已排除在疊樓和面積統計之外。')
    if not views and report.get('discovery'):
        scan = report['discovery']
        return '需檢查圖面', (f"可讀房名 {scan['room_tags']} 個，牆線分區 {scan['wall_groups']} 塊。"
                           "未找到同時符合圖面和幾何條件的區域。")
    if not views:
        return '需檢查圖面', '沒有可安全拆出的平面。請核對圖名、單位及牆線。'
    walls = sum(v['counts'].get('wall_segments', 0) for v in views)
    msg = f'{len(views)} 張選區，{walls} 條候選牆線段。'
    checked = [v for v in views if 'supported' in v]
    if checked:
        rooms = sum(v.get('anchors',v['single_label']) for v in checked)
        valid = sum(v['supported'] for v in checked)
        msg += f'已分析 {len(checked)} 張，{rooms} 個房名標籤，{valid} 個有邊界支持。'
    else:
        msg += '未取得房間分析。'
    if bases:
        msg += f'另有 {len(bases)} 塊獨立底圖未計入。'
    if info['state'] == 'partial_proxy':
        msg += '仍有代理物件，可能缺線。'
    recovered = sum(v.get('supplemental',0) for v in checked)
    if recovered:
        msg += f'其中 {recovered} 個由門洞與封閉牆線補回。'
    return '已拆圖，待複核', msg


def analyze(source, dest, cfg):
    # Only the locally configured pipeline is executable. No per-drawing settings.
    cmd = [str(Path(sys.executable).with_name('python.exe') if os.name == 'nt'
               else sys.executable), str(PIPELINE / 'cad_drop.py'), str(source),
           '--sheets', '--no-open', '--scale', '0.001', '--out', str(dest),
           '--graph-root', cfg['graph']]
    env = dict(os.environ, PYTHONUTF8='1', PYTHONPATH=cfg['pythonpath'],
               DBMCP_DWG2DXF=cfg['converter'])
    with (dest / 'analysis.log').open('wb') as log:
        p = subprocess.run(cmd, cwd=PIPELINE, env=env, stdin=subprocess.DEVNULL,
                           stdout=log, stderr=subprocess.STDOUT, timeout=600,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if p.returncode:
        raise ValueError('分析失敗，請查看紀錄並核對格式或檔案完整性。')
    report, = dest.glob('sheets-*/sheets.json')
    status, detail = summarize(json.loads(report.read_text(encoding='utf8')))
    page = report.with_name('index.html')
    if not page.is_file():
        raise ValueError('缺少複核頁面。')
    return dict(status=status, detail=detail, page=str(page))


class Inbox:
    def __init__(self, cfg, worker=analyze):
        self.cfg = cfg
        self.worker = worker
        self.root = Path(cfg['root']).resolve()
        self.out = self.root / 'results'
        self.out.mkdir(parents=True, exist_ok=True)
        self.book = self.out / 'history.json'
        self.rows = {}
        if self.book.exists():
            self.rows = json.loads(self.book.read_text(encoding='utf8'))
        self.pending = {}
        self.finished = {}

    def scan(self, now):
        paths = set(self.root.iterdir())
        paths.update(Path(s) for s in self.cfg.get('extra_files', []))
        seen = set()
        for path in sorted(paths):
            if path.suffix.lower() not in TYPES or path.name.startswith(('~', '.')):
                continue
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                sig = stamp(path)
            except OSError:
                continue
            seen.add(path)
            if self.finished.get(path) == sig:
                continue
            prev, since = self.pending.get(path, (None, now))
            if prev != sig:
                self.pending[path] = sig, now
            elif now - since >= 5:
                if self.process(path, sig):
                    self.finished[path] = sig
                    self.pending.pop(path, None)
                else:
                    self.pending[path] = sig, now
                break
        else:
            for items in (self.pending, self.finished):
                for old in set(items) - seen:
                    del items[old]

    def process(self, path, sig):
        self.dashboard('分析中　' + path.name)
        try:
            with tempfile.TemporaryDirectory(prefix='cad-inbox-') as tmp:
                source = Path(tmp) / path.name
                shutil.copyfile(path, source)
                peer = original_path(path)
                if peer:
                    shutil.copyfile(peer, Path(tmp) / peer.name)
                if stamp(path) != sig or source.stat().st_size != sig[0]:
                    return False
                with source.open('rb') as f:
                    key = hashlib.file_digest(f, 'sha256').hexdigest() + path.suffix.lower()
                if peer:
                    with (Path(tmp) / peer.name).open('rb') as f:
                        key += '+' + hashlib.file_digest(f,'sha256').hexdigest()
                key = 'sheets-v4-' + key
                row = self.rows.get(key, {})
                if row.get('ok') and Path(row['page']).is_file():
                    if path.name not in row['names']:
                        row['names'].append(path.name)
                        publish(self.book, self.rows)
                    return True
                dest = Path(tempfile.mkdtemp(prefix='job-', dir=self.out))
                try:
                    result = self.worker(source, dest, self.cfg)
                    result['ok'] = True
                except Exception as exc:
                    logging.exception('Analysis failed for %s', path.name)
                    detail = str(exc) if isinstance(exc, ValueError) else '分析中斷或逾時，請查看紀錄。'
                    result = dict(ok=False, status='未完成', detail=detail,
                                  page=str(dest / 'analysis.log'))
                if stamp(path) != sig:
                    return False
                result.update(names=[path.name], time=time.strftime('%Y-%m-%d %H:%M:%S'))
                self.rows[key] = result
                publish(self.book, self.rows)
                return True
        except OSError:
            logging.exception('Waiting to retry %s', path.name)
            return False

    def dashboard(self, state):
        cards = []
        old = []
        shown = set()
        for key,row in sorted(self.rows.items(),key=lambda pair: pair[1]['time'],reverse=True):
            page = Path(row['page']).relative_to(self.root).as_posix()
            title = '查看報告' if row['ok'] else '查看紀錄'
            group = old if not key.startswith('sheets-v4-') or shown.issuperset(row['names']) else cards
            shown.update(row['names'])
            group.append(f'<article><small>{escape(row["time"])}</small>'
                         f'<h2>{escape(" · ".join(row["names"]))}</h2>'
                         f'<strong>{escape(row["status"])}</strong>'
                         f'<p>{escape(row["detail"])}</p><a href="{escape(page)}">{title} →</a></article>')
        stamp_text = time.strftime('%m-%d %H:%M:%S')
        page = f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="10">
<title>CAD 收圖箱</title><style>
body{{max-width:850px;margin:35px auto;padding:0 5%;font:16px/1.65 "Microsoft JhengHei",sans-serif;
background:#f0f4f6;color:#183749;overflow-wrap:anywhere}}
header,article{{background:white;border-radius:16px;padding:18px 5%;margin:14px 0}}
header{{background:#173749;color:white}}h1,h2,p{{margin:6px 0}}small{{opacity:.8}}
a,strong{{color:#016755}}header b{{color:#91f1cc}}a{{font-weight:700}}
</style><header><small>本機分析　／　最後更新 {stamp_text}</small>
<h1>CAD 收圖箱</h1><b>{escape(state)}</b>
<p>把毫米製 DWG 或 DXF 放在這一層。只讀取原圖，不掃描子資料夾。結果僅供複核。</p></header>
<p>每 10 秒刷新。分析中請稍候。若監聽停止或長時間沒有更新，請雙擊「啟動監聽」。
天正原圖和副本請放在同一層，例如「學校.dwg」與「學校_t3.dwg」。工具會自動配對，不會代為轉 T3 或扣額度。</p>
{''.join(cards) or '<article>等待第一張圖紙</article>'}<details><summary>過去版本的紀錄</summary>{''.join(old)}</details></html>"""
        publish(self.root / '查看結果.html', page)


def serve(config, stop=False):
    cfg = json.loads(config.read_text(encoding='utf-8-sig'))
    flag = config.with_suffix('.stop')
    if stop:
        flag.touch()
        return
    with exclusive(config.with_suffix('.lock')) as acquired:
        if not acquired:
            return
        flag.unlink(missing_ok=True)
        inbox = Inbox(cfg)
        last = 0
        while not flag.exists():
            try:
                now = time.monotonic()
                before = len(inbox.finished)
                inbox.scan(now)
                if last == 0 or now - last >= 15 or len(inbox.finished) != before or inbox.pending:
                    inbox.dashboard(f'監聽中　等待穩定或重試 {len(inbox.pending)} 份'
                                    if inbox.pending else '監聽中')
                    last = now
            except Exception:
                logging.exception('Inbox poll failed')
            time.sleep(2)
        inbox.dashboard('已停止')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('--stop', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(filename=args.config.with_suffix('.log'), encoding='utf8',
                        format='%(asctime)s %(message)s')
    try:
        serve(args.config, args.stop)
    except Exception:
        logging.exception('Cannot initialize watcher')
        raise
