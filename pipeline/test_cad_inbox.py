import json
from pathlib import Path

from cad_inbox import Inbox, exclusive, summarize


def setup_box(tmp_path, worker=None):
    calls = []

    def run(path, dest, cfg):
        calls.append(path.read_bytes())
        page = dest / 'index.html'
        page.write_text('ok')
        return dict(page=str(page), status='review', detail='counts')

    return Inbox(dict(root=str(tmp_path)), worker or run), calls


def test_wait_for_copy_and_skip_other_files(tmp_path):
    box, calls = setup_box(tmp_path)
    drawing = tmp_path / '圖紙.DWG'
    for filename in ('~tmp.dwg', 'foo.txt', 'results/other.dxf', 'a.dwg.part'):
        (tmp_path / filename).write_bytes(b'ignore')
    drawing.write_bytes(b'a')
    box.scan(0)
    drawing.write_bytes(b'ab')
    box.scan(6)
    box.scan(10)
    assert not calls
    box.scan(12)
    assert calls == [b'ab']
    assert drawing.read_bytes() == b'ab'


def test_content_identity_and_restart(tmp_path):
    box, calls = setup_box(tmp_path)
    first = tmp_path / 'a&b.dxf'
    first.write_bytes(b'ab')
    box.scan(0)
    box.scan(6)
    assert calls == [b'ab']
    second, calls = setup_box(tmp_path)
    (tmp_path / 'copy.dxf').write_bytes(b'ab')
    for t in (0, 6, 8, 11):
        second.scan(t)
    assert not calls
    row, = json.loads(second.book.read_text(encoding='utf8')).values()
    assert row['names'] == ['a&b.dxf', 'copy.dxf']
    first.write_bytes(b'abc')
    second.scan(20)
    second.scan(26)
    assert calls == [b'abc']
    second.dashboard('ready')
    assert 'a&amp;b' in (tmp_path / '查看結果.html').read_text(encoding='utf8')


def test_single_worker(tmp_path):
    with exclusive(tmp_path / 'guard') as one:
        with exclusive(tmp_path / 'guard') as two:
            assert one and not two
    with exclusive(tmp_path / 'guard') as again:
        assert again


def test_held_and_unverified_results():
    assert summarize(dict(compatibility=dict(blocked=True), skipped='missing', views=[])) == (
        '待轉 T3', 'missing')
    review = dict(compatibility=dict(blocked=False, state='partial_proxy'),
                  views=[dict(file='v.dxf', counts=dict(wall_segments=99), single_label=4,
                              supported=0), dict(skipped='ambiguous')])
    status, body = summarize(review)
    assert '待複核' in status and '99 條' in body and '0 個有邊界支持' in body and '缺線' in body


def test_error_does_not_block_next_file(tmp_path):
    def run(path, dest, cfg):
        if path.stem == 'first':
            raise ValueError('invalid')
        return dict(page=str(path), status='review', detail='ok')
    box, _ = setup_box(tmp_path, run)
    for name in ('first.dwg', 'second.dwg'):
        (tmp_path / name).write_text(name)
    for t in (0, 6, 8, 14):
        box.scan(t)
    assert [r['ok'] for r in box.rows.values()] == [False, True]
