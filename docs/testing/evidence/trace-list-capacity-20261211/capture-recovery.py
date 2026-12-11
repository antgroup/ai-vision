"""Build a Go test overlay that exports real paired-provider list responses.

Run: python capture-recovery.py <SigNoz checkout> <temporary output directory>
Then run TestOceanBaseLargeTraceListRecovery with the printed -overlay path,
an isolated SQL DSN, and the paired Django source/interpreter. The overlay only
adds response export to the existing test; it does not change production code.
"""

import json
import re
import sys
from pathlib import Path

signoz, output = (Path(arg).resolve() for arg in sys.argv[1:])
output.mkdir(parents=True, exist_ok=True)
source = signoz / "pkg/modules/aivision/trace_recovery_integration_test.go"
repo = Path(__file__).resolve().parents[4]
types = (repo / "ai-vision/vfe/src/components/traces-otel/types.ts").read_text()
field_block = re.search(r"export const TRACE_LIST_FIELDS = \[(.*?)\]", types, re.S)
fields = re.findall(r'"([^"]+)"', field_block.group(1)) + ["ioPreview"]
export = f'''
from pathlib import Path
with patch.object(provider, '_context', return_value=(_SigNozClient(config),config)):
    for limit in (20,5):
        with query_memory_scope():
            captured = provider.query_traces(TraceListQuery(space,None,{{**params,'fields':{fields!r},'limit':limit}}))
        assert captured['meta']['totalItems'] == 40
        assert captured['meta']['queryMode'] == 'streamed_trace_recovery'
        assert captured['meta']['singleSnapshot'] is True
        assert captured['data'][0]['span_count'] == 360
        destination = Path({str(output)!r}) / ('recovered-page-%d.json' % limit)
        destination.write_text(json.dumps(captured,ensure_ascii=False,indent=2)+'\\n')
        print('Captured real provider response:', destination.name)
'''
text = source.read_text()
marker = "    print('global Token ordering, filtering and facets: passed')\n"
assert text.count(marker) == 1
overlay_source = output / source.name
overlay_source.write_text(text.replace(marker, marker + export))
overlay = output / "overlay.json"
overlay.write_text(json.dumps({"Replace": {str(source): str(overlay_source)}}))
print(overlay)
