"""Drawing-specific take-off for dwgLAB BUSNSS-Offcs-Trdtnl_AB (metres).

The grid comes from the converted plan. Choices of centre lines, zone mergers,
floor repetition, activity and glazing are engineering assumptions, not OCR.
"""
import json
import sys
from pathlib import Path

import ezdxf


def takeoff(source):
    drawing = ezdxf.readfile(source)
    ms = drawing.modelspace()
    labels = {e.dxf.text for e in ms.query('TEXT MTEXT')}
    views = ['Ground Floor Plan', 'First Floor Plan', 'Typical Floor Plan',
             'Tenth Floor Plan', 'Rooftop Floor Plan', 'Roof Floor Plan']
    if not set(views).issubset(labels):
        raise ValueError('Wrong DWG or missing plan labels')
    lines = []
    for e in ms:
        if e.dxf.layer not in ('WALL 1 150', 'DOOR WINDOW 1 150'):
            continue
        if e.dxftype() == 'LINE':
            p = [e.dxf.start, e.dxf.end]
        elif e.dxftype() == 'LWPOLYLINE':
            p = list(e.get_points('xy'))
            if e.closed:
                p.append(p[0])
        else:
            continue
        lines.extend([(a[0], a[1], b[0], b[1]) for a,b in zip(p,p[1:])])
    xs, ys, section = [], [], []
    for x,y,u,v in lines:
        if 79 < x < 117 and 74 < y < 85:
            xs.extend([x,u])
            ys.extend([y,v])
        if 32 < x < 67 and -10 < y < 28 and abs(y-v)<.001 and abs(u-x)>5:
            section.append(y)
    def read(values, target):
        value = min(values, key=lambda v:abs(v-target))
        if abs(value-target)>.012:
            raise ValueError(f'Drawing datum missing near {target}')
        return value
    x0, y0 = read(xs,80.082), read(ys,74.881)
    def X(x):
        return round(read(xs,x)-x0, 3)
    def Y(y):
        return round(read(ys,y)-y0, 3)
    w1, left, lift, spine, court, court2, east, escape = map(
        X, [88.307,96.332,98.507,101.707,105.957,109.457,113.707,116.307])
    apron, neck, low, high, north, landing, ctop = map(
        Y, [77.637,79.137,78.537,79.837,83.987,81.687,82.387])
    z = [round(read(section, -8.549),3)]
    z += [round(read(section, -4.649+i*3.1),3) for i in range(11)]
    assert abs(z[1]-z[0]-3.9)<.01
    slope = (read(ys,75.141)-y0)/east
    floors, shades = [], []
    for i in range(11):
        rooms = []
        floor = f'F{i+1:02}'
        def add(key,use,group,pts):
            rooms.append(dict(name=f'{floor} {key}',use=use,group=group,polygon=pts))
        def box(key,use,group,a,b,c,d):
            def bottom(x):
                return round(slope*x,4) if b == 0 else b
            add(key,use,group,[(a,bottom(a)),(c,bottom(c)),(c,d),(a,d)])
        core, edge = '核心服務','周邊'
        if i == 0:
            box('WestFront','接待',edge,.8,0,w1,2.13)
            box('WestLobby','大廳',edge,w1,0,15.0,2.13)
            box('WestWC','廁所',core,15.0,0,left,2.13)
            box('WestPass','走廊',core,.8,2.13,left,neck)
        elif i < 10:
            box('WestEnd','辦公',edge,0,0,w1,neck)
            box('WestWC','廁所',core,w1,0,9.8,3.0)
            box('WestLink','走廊',core,w1,3.0,9.8,neck)
            box('WestOffice','辦公',edge,9.8,0,left,neck)
        if i == 0:
            box('Entry','大廳',edge,left,0,spine,apron)
        box('Lift','機房',core,left,neck,lift,landing)
        box('LiftBack','機房' if i in (0,10) else '儲藏',core,left,landing,lift,north)
        box('Stair','樓梯',core,lift,high,spine,north)
        add('LiftHall','大廳' if i==0 else '走廊',core,
            [(left,apron),(spine,apron),(spine,high),(lift,high),(lift,neck),(left,neck)])
        box('Spine','走廊',core,spine,low,east,high)
        if i == 0:
            box('EastWC','廁所',core,spine,0,22.85,low)
            box('EastLobby','大廳',edge,22.85,0,court2,low)
            box('EastReception','接待',edge,court2,0,east,low)
            box('EastOpen','辦公',edge,spine,high,east,north)
        else:
            box('OfficeSW','辦公',edge,spine,0,court,low)
            box('OfficeSE','辦公',edge,court2,0,east,low)
            box('SouthWC','廁所',core,court,0,court2,1.55)
            box('SmallOffice','辦公',core,court,1.55,court2,low)
            box('MeetNW','會議' if i<10 else '辦公',edge,spine,high,court,north)
            box('MeetNE','會議' if i<10 else '辦公',edge,court2,high,east,north)
            box('NorthWC','廁所',core,court,ctop,court2,north)
        level = round(z[i]-z[0],3)
        height = round(z[i+1]-z[i],3)
        floors.append(dict(label=floor,level=level,height=height,rooms=rooms,
            sheet=views[0 if i==0 else 1 if i==1 else 2 if i<9 else 3 if i==9 else 4]))
        mid = (east+escape)/2
        def flight(a,b,c,d,lo,hi):
            shades.append([[a,b,lo],[c,b,lo],[c,d,hi],[a,d,hi]])
        half = level+height/2
        # Two sloping flights and landings, with no conditioned stair tower.
        flight(east,low+1.1,mid,north-1.25,level,half)
        flight(mid,north-1.25,escape,low+1.1,half,level+height)
        flight(east,north-1.25,escape,north,half,half)
        flight(east,low,escape,low+1.1,level,level)
    return dict(name='AtrioOffice',floors=floors,shades=shades,section_levels=z,
                source_units=int(drawing.units),assumed_unit='m',origin=[x0,y0],
                reference='https://www.dwglab.com/projects/business/offices/traditional-office-space/multiple-floor-building-of-offices/')


if __name__ == '__main__':
    Path(sys.argv[2]).write_text(json.dumps(takeoff(sys.argv[1]),indent=2,ensure_ascii=False),encoding='utf8')
