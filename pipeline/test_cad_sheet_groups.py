"""Controls for exploded windows and multi-building labels."""
import cad_sheet_review as sheet
from cad_mainland_review import anonymous_glazing


def opening():
    walls = [[x,0,x,450,'wall','WALL'] for x in (0,1800)]
    refs = [[*row[:4],'reference','0'] for row in walls]
    refs += [[1800,y,0,y,'reference','0'] for y in (0,150,300,450)]
    return walls,refs


def test_four_rails_and_two_jambs_in_either_direction():
    walls,refs=opening()
    lines,n=anonymous_glazing(walls,refs,.001)
    assert n==1 and len(lines)==4 and all(s[-1]=='window' for s in lines)
    def rotate(s):
        a,b,c,d,*rest=s
        return [-b,a,-d,c,*rest]
    assert anonymous_glazing(list(map(rotate,walls)),list(map(rotate,refs)),.001)[1]==1


def test_layer_zero_cabinets_and_stair_lines_do_not_fill_gaps():
    walls,refs=opening()
    for lines,edges in (([],refs),(walls[:1],refs),(walls,refs[1:]),(walls,refs[:-1]),
                        (walls,[[*s[:-1],'STAIR'] for s in refs]),(walls,None)):
        assert anonymous_glazing(lines,edges,.001)==([],0)
    refs[3][1]=refs[3][3]=20
    assert anonymous_glazing(walls,refs,.001)==([],0)


def test_distinct_numbered_buildings_and_missing_identity():
    frames=[(i,0,i+60000,40000) for i in (0,70000,140000)]
    labels=[]
    for a,b,c,d in frames:
        labels += [('一层平面图',a+25000,4000,400,'PUB_TEXT')]
        labels += [('寝室',a+x,14000,300,'PUB_TEXT') for x in (12000,20000,30000)]
    labels += [('1#宿舍楼',56000,4200,300,'TEXT'),('2号宿舍楼',126000,4200,300,'TEXT'),
               ('4#宿舍楼',160000,30000,300,'TEXT')]
    views=sheet.locate(labels,frames,.001)['views']
    assert [v.get('building') for v in views]==['1','2',None]
    assert [v['ambiguous'] for v in views]==[False,False,True]
    labels.append(('2#宿舍楼',196000,4200,300,'TEXT'))
    views=sheet.locate(labels,frames,.001)['views']
    assert [v['ambiguous'] for v in views]==[False,True,True]


def test_number_conflict_and_overlapping_views_remain_held():
    views=[dict(frame=i,bounds=[i,0,i+3,4],floor='一层') for i in (1,2)]
    sheet.name_views(views,{1:{'1'},2:{'2'}})
    assert all(v['ambiguous'] for v in views)
    sheet.name_views(views[:1],{1:{'1','2'}})
    assert views[0]['ambiguous']
