"""Input-only zoom for axis-aligned candidate segments, independent of ground truth."""
from PIL import Image, ImageDraw

PROMPT = ('Inspect the horizontal center of this magnified floor plan. The red arrows '
          'point at the same horizontal row. Does a solid wall or the interior of a '
          'double-line wall run between them? Answer 1 for wall or 0 for empty space. '
          'Only one digit.')


def focus_view(image, endpoints):
    (x,y),(u,v) = endpoints
    if (x==u)==(y==v):
        raise ValueError('Expected a nonzero axis-aligned segment')
    if x==u:
        image = image.transpose(Image.Transpose.TRANSPOSE)
        x,y,u,v = y,x,v,u
    a,b = sorted((x,u))
    if a<0 or b>=image.width or y<0 or y>=image.height:
        raise ValueError('Segment outside image')
    segment = Image.new('RGB',(b-a+1,41),'white')
    segment.paste(image,(-a,20-y))
    view = Image.new('RGB',(336,168),'white')
    view.paste(segment.resize((280,168),Image.Resampling.NEAREST),(28,0))
    draw = ImageDraw.Draw(view)
    for left,right in ((2,27),(333,308)):
        draw.polygon([(left,72),(left,96),(right,84)],fill=(222,10,31))
    return view


def prepare(source, plans, output):
    import json
    output.mkdir(parents=True,exist_ok=False)
    rows = [json.loads(s) for s in (source/'samples.jsonl').read_text('utf8').splitlines()]
    for r in rows:
        if r['split'] not in ('train','val'):
            raise ValueError('Test set remains sealed')
        style = ('line','solid')[r['style']]
        path = plans/style/(r['pair']+'.png')
        xy = [(p[0]+r['offset'][0],p[1]+r['offset'][1]) for p in r['local_xy']]
        with Image.open(path) as im:
            view = focus_view(im,xy)
        view.save(output/r['image'])
    for name in ('samples.jsonl','attribution.txt'):
        (output/name).write_bytes((source/name).read_bytes())
    with (output/'attribution.txt').open('a',encoding='utf8') as out:
        out.write('Derived zooms: candidate centered, rotated and rescaled, arrows in white margins.\n')


if __name__=='__main__':
    from pathlib import Path
    import sys
    prepare(*map(Path,sys.argv[1:]))