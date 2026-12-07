"""Node runs the same pure engine that the standalone browser page uses."""
import json
from pathlib import Path
import shutil
import subprocess
from .dataset import wire


def projections(samples):
    script = """const fs=require('fs'),vm=require('vm');vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8'));
const samples=JSON.parse(fs.readFileSync(0,'utf8'));
const result=samples.map(s=>({id:s.id,metrics:s.batches.map(b=>{const p=ReportCore.project(s.events,b.cutoff,'B',s.gaps);return {batch_id:b.id,...p.counts,chapters:p.chapters.length,todo:p.todo.map(x=>({id:x.id,count:x.todos.length,state:x.state}))}}),A:ReportCore.project(s.events,s.batches.at(-1)?.cutoff||0,'A',s.gaps),B:ReportCore.project(s.events,s.batches.at(-1)?.cutoff||0,'B',s.gaps)}));process.stdout.write(JSON.stringify(result));"""
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node required for shared browser projection engine")
    p = subprocess.run([node, "-e", script, str(Path(__file__).with_name("core.js"))], input=wire(samples), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError("projection engine failed: " + p.stderr.decode("utf-8", "replace")[:300])
    return json.loads(p.stdout)
