-- THE DANGLING KEY (DESIGN-W11DEL r1 A3.7 (i)-(iii); OI-1180 (c)): published pages whose CURRENT revision cites a row
-- that is not there. Promoted from the reviewed reader /home/user/km-runs/s147/reset/run-1/watch/readers/pubdang.sql
-- (PLAN-W11DEL r0 DEL-8); the same counts, returned as columns. READ ONLY; counts only.
-- r1 (REVIEW-DEL8-card m-13): rule (iii) also reads page_revisions.contributing_relation_ids (MG-7, 0086).
-- Marker kinds: src/km/synth/lint.py ([[claim:<64 hex>]], [[c:<cluster uuid>]], [[rel:<relation uuid>]]).
WITH cur AS MATERIALIZED (
  SELECT p.page_id, r.markdown, r.contributing_claim_ids, r.contributing_relation_ids
  FROM km.pages p JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev
  WHERE p.current_rev > 0
), x AS MATERIALIZED (
  SELECT c.page_id,
    (SELECT count(*) FROM unnest(c.contributing_claim_ids) u(cid)
      WHERE NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.claim_id = u.cid)) AS contrib_missing,
    (SELECT count(*) FROM unnest(c.contributing_claim_ids) u(cid)
      JOIN km.claims k ON k.claim_id = u.cid JOIN km.documents d ON d.doc_id = k.doc_id
      WHERE CAST(d.status AS text) NOT IN ('active', 'degraded')) AS contrib_nonlive_doc,
    (SELECT count(*) FROM unnest(coalesce(c.contributing_relation_ids, '{}')) u(rid)
      WHERE NOT EXISTS (SELECT 1 FROM km.relations k WHERE k.relation_id = u.rid)) AS contrib_rel_missing,
    (SELECT count(*) FROM regexp_matches(c.markdown, '\[\[claim:([0-9a-f]{64})\]\]', 'g') m
      WHERE NOT EXISTS (SELECT 1 FROM km.claims k WHERE k.claim_id = m[1])) AS claim_marker_dead,
    (SELECT count(*) FROM regexp_matches(c.markdown, '\[\[c:([0-9a-f-]{36})\]\]', 'g') m
      WHERE NOT EXISTS (SELECT 1 FROM km.clusters k WHERE CAST(k.cluster_id AS text) = m[1])) AS c_marker_dead,
    (SELECT count(*) FROM regexp_matches(c.markdown, '\[\[rel:([0-9a-f-]{36})\]\]', 'g') m
      WHERE NOT EXISTS (SELECT 1 FROM km.relations k WHERE CAST(k.relation_id AS text) = m[1])) AS rel_marker_dead
  FROM cur c
)
SELECT count(*) AS published,
  count(*) FILTER (WHERE contrib_missing > 0) AS pub_dangling_pages,
  count(*) FILTER (WHERE claim_marker_dead > 0) AS claim_marker_dead_pages,
  count(*) FILTER (WHERE c_marker_dead > 0) AS c_marker_dead_pages,
  count(*) FILTER (WHERE rel_marker_dead > 0) AS rel_marker_dead_pages,
  count(*) FILTER (WHERE contrib_nonlive_doc > 0) AS nonlive_doc_pages,
  count(*) FILTER (WHERE contrib_rel_missing > 0) AS contrib_rel_missing_pages,
  count(*) FILTER (WHERE contrib_missing > 0 OR claim_marker_dead > 0 OR c_marker_dead > 0
    OR rel_marker_dead > 0 OR contrib_nonlive_doc > 0 OR contrib_rel_missing > 0) AS dangling_key_pages
FROM x
