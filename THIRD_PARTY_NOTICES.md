<!-- doc: title="Third-party notices" status=current date=2027-01-01 owner=boltz-jl -->
# Third-party notices

## pcb-layout-skill

Adapted from **pcb-layout-skill** (https://github.com/studio-edul/pcb-layout-skill, commit 6292162), MIT License:

| file in this repository | what was taken |
|---|---|
| `tools/gerber_check.py` | the Gerber and drill parser, rasteriser and the `layers`, `render`, `netcheck` and `diff` commands (changes: wrapped macro lines, net ties, input hashes) |
| `tests/gerber_fixtures.py` | the synthetic test board |
| `tests/test_gerber_check.py` | most test cases |
| `tools/power_audit.py` | the check list (power at signal width, ground returns, copper under connector shells, vias in pad rows, detours), adapted from its `skills/pcb-layout-design/references/routing_review.md` section 1 "Audit of a routed board" (prose; the code is new) |
| `bdgen/layout/block_rules.py` | the block rules B1-B5, B9, B14-B16 of the skill's block-rule table (wording and limits; B16's distances, B1's value bands and B2's first-cap value are bdgen's), expressed as placement contracts and measured as the module docstring states |

Its license:

```
MIT License

Copyright (c) 2026 studio-edul

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
