"""Diagnose geometry rewriting in the view and evaluate a two-guard candidate.

The existing geometry/level synchronization is preserved when the actual input
changes. The candidate intentionally stops implicit normalization on unrelated
view edits; whether that policy is wanted upstream must be confirmed.
"""
import os
from decimal import Decimal

import psycopg

from test_reach_length_guard import TestNetwork, apply_candidate, check_demo, test_regular


def guard_view(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT pg_get_functiondef('tww_app.ft_vw_tww_reach_update()'::regprocedure)")
        original = cur.fetchone()[0]
        start = "      -- Start point"
        end = "      END IF;"
        begin = original.index(start)
        finish = original.index(end, original.index("-- End point", begin)) + len(end)
        guard = """      IF ST_AsEWKB(NEW.progression3d_geometry) IS DISTINCT FROM ST_AsEWKB(OLD.progression3d_geometry)
         OR NEW.rp_from_level IS DISTINCT FROM OLD.rp_from_level
         OR NEW.rp_to_level IS DISTINCT FROM OLD.rp_to_level THEN
"""
        cur.execute(original[:begin] + guard + original[begin:finish] +
                    "\n      END IF;\n" + original[finish:])


def main():
    t = TestNetwork()
    with psycopg.connect(os.environ["TEKSI_DB_DSN"]) as conn:
        t.__class__.conn = conn
        old_demo = check_demo(conn,t,"baseline")
        old = test_regular(conn,t,"baseline")
        conn.rollback()
        apply_candidate(conn)
        guard_view(conn)
        new_demo = check_demo(conn,t,"two_guards")
        new = test_regular(conn,t,"two_guards")
        for key in ("new_reach","elevation_edit","geometry_edit","zero_level","null_level"):
            assert old[key] == new[key], (key,old[key],new[key])
        assert new["manual_length"] == Decimal("25.25")
        assert new["after_remark"] == new["manual_length"]
        print("TWO_GUARDS_PRESERVED",len(old_demo)-len(new_demo),"OF",len(old_demo),flush=True)
        assert not new_demo, new_demo
        conn.rollback()

if __name__ == "__main__":
    main()
