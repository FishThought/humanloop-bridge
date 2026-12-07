import json
from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT=Path(__file__).resolve().parent.parent

class Tree(HTMLParser):
    def __init__(self):super().__init__();self.stack=[];self.heading_ancestors=None
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if 'board-head' in attrs.get('class','').split():self.heading_ancestors=list(self.stack)
        if tag not in ('meta','link','input','br','hr','img','path'):self.stack.append((tag,attrs.get('id'),attrs.get('class','')))
    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0]==tag:self.stack=self.stack[:i];break

class CanvasRestorationTests(unittest.TestCase):
    def test_heading_is_outside_split_and_focus_wraps_both(self):
        tree=Tree();tree.feed((ROOT/'static/next/index.html').read_text(encoding='utf-8'))
        self.assertIsNotNone(tree.heading_ancestors)
        self.assertFalse(any(x[1]=='workspace' for x in tree.heading_ancestors))
        self.assertTrue(any(x[1]=='canvas-workbench' for x in tree.heading_ancestors))

    def test_original_engine_and_preserved_matrix(self):
        app=(ROOT/'static/next/app.js').read_text(encoding='utf-8')
        self.assertIn('layout:RouteMatrixLayout.layout',app)
        self.assertIn('WorkflowBoard.mount',app)
        self.assertIn('CanvasPaneLayout.mount',app)
        self.assertIn('Escape',app)

    def test_split_bounds_and_original_node_size(self):
        if not shutil.which('node'):self.skipTest('node unavailable')
        script=r'''import fs from 'node:fs';import vm from 'node:vm';
const c={};vm.createContext(c);
vm.runInContext(fs.readFileSync('static/next/canvas-pane-layout.js','utf8'),c);
vm.runInContext(fs.readFileSync('static/next/vendor/trace-canvas.js','utf8'),c);
for(const width of [760,800,931,1280,2400])for(const ratio of [0,.25,.38,.65,1]){
 const d=c.CanvasPaneLayout.dimensions(width,ratio);
 if(d.stacked||d.left<379.99||d.right<299.99||Math.abs(d.left+d.right+10-width)>.01)throw Error(JSON.stringify({width,ratio,d}));
}
for(const width of [0,320,580,759])if(!c.CanvasPaneLayout.dimensions(width,.38).stacked)throw Error('narrow pane not stacked');
const nodes=[{id:'S1'},{id:'S2'}],edges=[{source:'S1',target:'S2',relation:'sequence'}];
const g=c.TraceCanvas.layout(nodes,edges);
for(const p of g.positions.values())if(p.w!==238||p.h!==100)throw Error('upstream size changed');
console.log('SPLIT_BOUNDS_AND_UPSTREAM_238x100_PASS');'''
        r=subprocess.run(['node','--input-type=module','-e',script],cwd=str(ROOT),capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        self.assertIn('238x100_PASS',r.stdout)
