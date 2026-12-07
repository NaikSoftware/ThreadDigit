# research:low-trim-routing

I found four techniques with sources that, combined, give about one trim per colour region. Two connector rules are my own, not from a source: tip-to-tip/root-to-root fur chaining and the visibility cost weights.

1) Ink/Stitch: source read from a shallow clone (/tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib).
- Fill (tatami_fill.py)
  - Rows: the shape is cut by parallel grating lines into row segments.
  - Graph: a networkx MultiGraph. Each row segment is an edge ("segment") between its two boundary endpoints. The outline between neighbouring endpoints is also added as edges ("outline"), and every other outline edge is doubled ("extra"). This gives every node degree 4, so an Euler circuit exists. graph_make_valid calls nx.eulerize as a fallback.
  - Row order: find_stitch_path runs Hierholzer's algorithm, and pick_edge always prefers a "segment" edge. That produces back-and-forth "lawn mowing" order. The code comment notes it tends to sew travel before the rows that cover it.
  - The Euler circuit only decides row ORDER. collapse_sequential_outline_edges merges runs of outline edges into one (start, end) hop. travel() then recomputes the hop's geometry with nx.shortest_path on a separate travel graph.
  - Travel graph: three interior gratings at fill angle +45°, -45° and +90°, spaced 2 mm (1 mm if the shape area is under 10000 px²). Outline edges get weight 3x their length. Interior edges get weight length/(distance_to_outline + 0.1), so travel stays near the middle of the shape.
  - Key trick: each travel edge records which row segments it crosses (STRtree "crosses"). Once a row is sewn, those travel edges are removed (path_to_stitches), so later travel can only pass under rows not yet sewn. Travel is smoothed, clamped inside the polygon and tagged 'travel'.
  - Guided fill reuses the same graph and path machinery with curved rows. I did not read it in detail.
- Running stitch and satin (utils/autoroute.py find_path)
  - Take the shortest path from start to end node and remove it from the graph.
  - At each node of that path, run nx.dfs_labeled_edges. A "forward" edge is appended and removed. A "reverse" edge is appended again (backtracking). A "nontree" edge is sewn there and back.
  - add_path_attribs walks the path in reverse: the LAST traversal of an edge is the visible stitch ("autorun"), and earlier traversals become "underpath". So the outbound pass is a hidden travel line and the return pass covers it.
  - auto_satin does the same: the first satin pass becomes centre-line running stitch, and the later satin covers it.
  - Separate components are joined with nx.k_edge_augmentation(graph, 1, avail=[(n1, n2, length)]), which adds the minimum total jump length.
  - Intersections and near-misses under 50 px are split into graph nodes (LineSegments).
  - Repeats are forced odd so a stroke ends at its far end.
- Trim and jump thresholds
  - Stitch plan: collapse_len defaults to 3.0 mm. A gap smaller than that gets no lock stitches. A per-object min_jump_stitch_length overrides it.
  - auto_run inserts a trim at a jump only when the trim option is on and the jump is over 0.75 mm.
  - auto_satin trims only when the part of the jump outside both shapes is over 1 mm.
  - After a trim, any underpath running stitch is deleted because it is pointless.

2) Machines and commercial software
- Brother machines have a user setting for jump-stitch trim: 5–50 mm in 5 mm steps. The manual page uses 25 mm as an example and gives no default. Jumps at or under the setting are not trimmed.
- Some machines treat N consecutive jumps as a trim. Wilcom has a "number of jumps" trim format, and its Schiffli docs say the default count is 1. So never emit runs of consecutive jump records without checking the target format.
- Wilcom (search snippet only): connectors under 3 mm are not visible; it trims when the next connector is longer than a user-set length.
- BERNINA (snippet only): it adds a trim when a connector is over 2 mm.
- Zhenyuan 2023 states the thread cutter is "slow and unreliable, often leaving strands".

3) Directional stroke placement
- Jobard & Lefer 1997 (PDF read)
  - dsep is the user spacing. Seeds are proposed at distance dsep from samples of the current streamline, on both sides. A seed is valid if it is more than dsep from every existing sample.
  - Integration in a direction stops when the new point comes within dtest of another sample. dtest = 0.5*dsep gives longer streamlines than 0.9*dsep.
  - Use a grid with cell size dsep for neighbour queries. A streamline queue makes seeds start next to existing lines, which gives coherent parallel strands.
- Zhenyuan et al., CGF 2023, "Directionality-Aware Design of Embroidery Patterns" (PDF read)
  - Trace streamlines, then constrained Delaunay with streamline edges forced in.
  - Build a minimum spanning tree over all edges, with connector cost ||p - q|| / density(midpoint). This prefers short connectors in dense areas.
  - Walk the tree depth-first and stitch every time an edge is traversed, forward or back, so every edge is doubled. The result is one continuous path, with explicit motivation to avoid trims.
- Brother patent US7996103 (photo stitch)
  - Short segments per pixel along the edge direction (normal angle + 90°). Each gets the nearest thread colour, and weak overlapping ones are pruned.
  - Per colour, greedy nearest-endpoint ordering.
  - A jump becomes a running stitch if at least 75% of it is covered by later-sewn segments. Otherwise it still becomes a running stitch if the colour difference to the stitches under it is ≤30 and the angle difference is ≤70 (both are the patent's example values). Otherwise it is split, or it stays a jump.
- Hertzmann 1998
  - Strokes follow the normal of the Sobel gradient. The direction is flipped to keep dot product ≥ 0 with the previous step and smoothed with fc.
  - A stroke stops when i > minLength and the canvas already matches better than the stroke colour, or at maxLength.
  - Impressionist settings: T=100, R=(8,4,2), fc=1, min=4, max=16. Strokes come out short and disconnected, so they are poor for trims unless chained.
- Long connected paths (best for trims):
  - Jobard–Lefer streamlines with dtest=0.5 dsep, plus a minimum spanning tree with doubled DFS
  - Ink/Stitch tatami/guided fill
  - Contour spirals. Ink/Stitch has single/double spiral, but I only saw the function names.

4) Fur strands
I found no source for strand chaining. The rules below are my own, built from the sourced pieces above:
- Make neighbouring strands share ends: tip→tip, then tip→root of the next strand, a zigzag like a feathered-edge satin. Every movement is then a visible strand and nothing is travel.
- Where neighbours are far apart, use the autoroute doubling: sew along the strand as hidden underpath and back as the visible stitch, then hop root to root.
- Travel is allowed only across pixels that later stitches will cover (≥0.75), or along already-sewn stitches of the same colour.

## Rules
- Work in mm internally. Pipeline per colour layer: generate strokes, build a connection graph, route one continuous path, and emit a jump or trim only where no hidden connector exists. Sew colours darkest to lightest so later layers cover travel.
- Streamlines (Jobard & Lefer): dsep = stitch row spacing, about 0.4–1.0 mm for dense fill or 1.5–3 mm for sparse fur. dtest = 0.5*dsep. Use a uniform grid with cell size dsep holding the samples. Integrate with RK2/RK4, step about 0.25*dsep, both directions from the seed. Stop when within dtest of another streamline's sample, outside the mask, or below a min-length cutoff. Seed candidates sit at ±dsep along the normal from each sample of the streamline at the head of a FIFO queue. Accept a seed only if it is ≥ dsep from all samples.
- Direction field from the photo: smoothed structure tensor or Sobel gradient. Stroke direction = gradient rotated 90° (the normal). Flip the sign to keep dot(prev, cur) ≥ 0 (Hertzmann). Low-pass the direction: d = fc*d + (1-fc)*d_prev, with fc in 0.25–1.
- Connecting strokes into one path (Zhenyuan 2023): build a candidate connector set between nearby stroke endpoints or samples, for example a Delaunay triangulation (scipy.spatial.Delaunay) or a k-NN within 2*dsep. Weight = length/density(midpoint), plus a penalty for crossing bare fabric (see the visibility cost rule). Edges = stroke edges (cost 0) + connectors. Take nx.minimum_spanning_tree, then DFS (nx.dfs_labeled_edges). Emit the edge on 'forward' and again on 'reverse', so each tree edge is sewn twice. The result is a single path with no trims.
- Underpath rule (Ink/Stitch autoroute.add_path_attribs): when an edge is traversed twice, the FIRST traversal is underpath (sparse running, about 2–3 mm stitches) and the LAST traversal is the visible stitch. Mark each edge as you scan the path in reverse; the last occurrence is the top stitch.
- Disconnected components: join with nx.k_edge_augmentation(G, 1, avail=[(u, v, dist)]) over nearest point pairs between components (Ink/Stitch). This minimises total jump length. Then decide per jump whether it can become a hidden run or must be a trim.
- Hidden-travel test (Brother US7996103 example values): rasterise the connector, then compute the fraction of its pixels covered by stitches emitted LATER, in any colour. If ≥ 0.75, sew it as running stitch. Otherwise, if the summed colour difference to the underlying same-layer stitches is ≤ 30 and the angle difference is ≤ 70 (or fewer than 2 pixels exceed a 30° difference), still use a running stitch. Otherwise split the connector or keep it as a jump.
- Fill regions (Ink/Stitch tatami): rows = shape ∩ parallel grating. Graph: rows as edges, outline between consecutive row endpoints as edges, every other outline edge doubled so every node has degree 4. Hierholzer with 'prefer a row edge' fixes the row order. For each hop between rows, take the shortest path on a separate interior travel grid at ±45° and +90° to the fill angle, spaced 2 mm (1 mm for small shapes). Boundary edges are weighted ×3 and interior edges length/(dist_to_outline + 0.1). Delete travel edges that cross rows once those rows are sewn.
- Fur strands, connector rule (derived, no source): sort strands along the fur band by projection on the band axis. Chain them alternately root→tip, tip→root (zigzag) whenever the gap between the shared ends is ≤ about 1.5*strand spacing. Each strand is then one stitch (split if over the max stitch length, about 7 mm) and there is no travel at all.
- Fur strands, sparse or isolated (derived): out-and-back. Sew as underpath along the strand, root→tip, in about 2 mm steps, then return tip→root as the visible single stitch, or the reverse. Hop to the next root only if the hop is covered by later stitches or ≤ about 1 mm; otherwise route through already-sewn strands of the same colour, using a shortest path on a graph of sewn segments.
- Strand ordering when no graph exists: greedy nearest endpoint with a KD-tree (scipy.spatial.cKDTree), allowing either end of each strand, then 2-opt with segment reversal on the connector cost. The cost is the visibility-weighted length, not plain Euclidean. This is a standard plotter-path heuristic, not from the sources read.
- Visibility cost for any connector (derived): cost = length_mm * (1 + K * uncovered_fraction), with K about 10, where uncovered_fraction counts pixels not covered by later stitches or by sewn stitches of the same colour. Use it as the edge weight for the minimum spanning tree and for shortest-path travel.
- Jump vs trim output (thresholds differ by tool and machine, keep them separate): Ink/Stitch collapse_len 3.0 mm (no lock stitches below it); Ink/Stitch auto_run trims a jump over 0.75 mm only when trimming is enabled; auto_satin trims if the part of the jump outside both shapes is over 1 mm; Brother machine auto-trim is user-set, 5–50 mm in 5 mm steps (no default stated); Wilcom says connectors under 3 mm are invisible (snippet); BERNINA auto-trims over 2 mm (snippet). Suggested default: hidden run if covered; a visible connector ≤ 1–2 mm is allowed as a run; otherwise jump + explicit TRIM with tie-off/tie-in lock stitches. Make the threshold a setting.
- Never emit runs of consecutive jump records unless you intend a trim: some machines and formats treat N consecutive jumps as a trim (Wilcom 'number of jumps' trim format; its Schiffli docs say the default count is 1). Split long travel into ≤ 12.1 mm moves only if the format needs it (DST).
- Validation metric for the spike: count trims per colour, total visible connector length (mm of connector not covered later), and stitch count. Target 1 trim per colour region. Fail the test if any visible connector is over the threshold without a trim.

## Risks
- Fur strand chaining (zigzag tip-tip/root-root, out-and-back) and the visibility-cost weights are my own derivations from the sourced pieces; no source describes them. Check them on a physical stitch-out.
- Brother US7996103: only about 100k of 169k characters were read, through a summarising fetcher. The thresholds 0.75/30/70/30/2 are the patent's example values, and the colour-difference units are unverified.
- Wilcom 3 mm 'invisible connector' and BERNINA 2 mm auto-trim come from search snippets, not pages I read. The Brother page gives a 5–50 mm range but no default (25 mm is only its example). I found no Tajima threshold.
- Not read in detail: Ink/Stitch guided_fill, contour_fill spirals, meander_fill and connect_geometries (function names only). Not read at all: Mebarki farthest-point seeding and the embroidery NPR papers (Cui et al., Chen et al.), which I only saw as search snippets.
- 2-opt for ordering strands is a standard heuristic I am assuming, not taken from a source. DFS edge doubling doubles thread on every connector, so dense trees can build up thick ridges; cap underpath density or use sparse 2–3 mm underpath stitches.
- Underpath travel works only if later stitches really cover it. With sparse fur (spacing ≥ 1.5 mm) coverage is low, so the 0.75 coverage test will often fail and trims come back. Then you may need to route along already-sewn strands, or accept short visible connectors.

## Sources
- /tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib/stitches/tatami_fill.py
- /tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib/stitches/utils/autoroute.py
- /tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib/stitches/auto_run.py
- /tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib/stitches/auto_satin.py
- /tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib/stitch_plan/stitch_plan.py
- /tmp/claude-1000/s/648573980996/scratchpad/src/inkstitch/lib/elements/element.py
- https://github.com/inkstitch/inkstitch
- https://misop.github.io/projects/Embroidery/files/Zhenyuan2023.pdf
- https://www.cg.tuwien.ac.at/courses/Visualisierung1/2015W/exercises/Streamlines_Jobard&Lefer.pdf
- https://mrl.cs.nyu.edu/publications/painterly98/hertzmann-siggraph98.pdf
- https://patents.google.com/patent/US7996103B2/en
- https://support.brother.com/g/s/hf/htmldoc/hsm/om/888p5x/en/07_03_07.html
- https://docs.wilcom.com/embroiderystudio/28/en/OnlineHelp/Setup/machines/machines-4.htm
- https://wilcom.com/resources/blog/minimizing-thread-trims-in-embroidery