"""Synthetic centreline validation must never depend on a source filename."""
import unittest
from shapely.geometry import box, LineString

from cad_net_check import confirm, constrain_openings


class NetTest(unittest.TestCase):
    def setUp(self):
        self.rows = [(str(i), box(i*3,0,i*3+3,4),2.8*3.8) for i in range(3)]
        self.axes = [('walls',LineString([(i*3,0),(i*3,4)])) for i in range(4)]
        self.axes.extend(('walls',LineString([(0,y),(9,y)])) for y in (0,4))
        self.edges = [LineString([(i*3+.1,0),(i*3+.1,4)]) for i in range(4)]
        self.edges.extend(LineString([(0,y),(9,y)]) for y in (.1,3.9))

    def test_recover_thickness(self):
        check = confirm(self.rows,self.axes,self.edges)
        self.assertEqual(check['width_mm'],{'walls':200})
        self.assertAlmostEqual(check['rooms'][0]['net_m2'],10.64)

    def test_door_can_only_use_physical_axis(self):
        across = [(0,0),(1,0)]
        along = [(0,0),(0,1)]
        items = [dict(choices=[across,along],evidence='arc'),dict(choices=[across])]
        constrain_openings(dict(physical=[along],virtual=[across]),items)
        self.assertEqual(items[0]['choices'],[along])
        self.assertEqual(items[0]['source_choices'],[across,along])
        self.assertFalse(items[1]['choices'])

    def test_fail_on_mismatch(self):
        for change in [('3',box(6,0,9,4),10.),('4',box(0,0,3,4),10.64)]:
            self.assertIsNone(confirm(self.rows[:2]+[change],self.axes,self.edges))
        self.assertIsNone(confirm(self.rows,self.axes[:-1],self.edges))
        self.assertIsNone(confirm(self.rows,self.axes,[]))

    def test_virtual_partition(self):
        self.axes[1]=('A-WALL-CNTR-VIRT',self.axes[1][1])
        self.assertIsNone(confirm(self.rows,self.axes,self.edges))
        rows=[(k,p,2.9*3.8 if int(k)<2 else a) for k,p,a in self.rows]
        self.assertEqual(len(confirm(rows,self.axes,self.edges)['virtual']),1)


if __name__=='__main__':
    unittest.main()