"""Price history of a whole set as numpy matrices, and the per-item trend numbers
the signals need. Used only by the daily scan (numpy is not installed on the website)."""
from __future__ import annotations

import datetime as dt
import warnings

import numpy as np

from . import history

MISSING = -1


class SetHistory:
    """dates: stored days before today (ascending); codes: sorted item codes;
    m[field]: int32 matrix codes x dates, -1 where the item had no Zero offers."""

    def __init__(self, dates, codes, m, prev_state):
        self.dates, self.codes, self.m, self.prev_state = dates, codes, m, prev_state

    @classmethod
    def load(cls, conn, eid: int, today: dt.date, days: int = 90) -> "SetHistory":
        since = today - dt.timedelta(days=days)
        rows = [r for r in history.blobs_for_set(conn, eid, since, today - dt.timedelta(days=1))]
        decoded = [(r.date, *history.decode(r.blob)) for r in rows]
        if not decoded:
            return cls([], np.zeros(0, np.int64), {f: np.zeros((0, 0), np.int32) for f in history.FIELDS}, None)
        all_codes = np.unique(np.concatenate([np.asarray(c, dtype=np.int64) for _, _, c, _ in decoded]))
        keep = [d for d, *_ in decoded if d >= since]
        m = {f: np.full((len(all_codes), len(keep)), MISSING, np.int32) for f in history.FIELDS}
        cur = {f: np.full(len(all_codes), MISSING, np.int32) for f in history.FIELDS}
        j = 0
        for d, kind, codes, cols in decoded:
            idx = np.searchsorted(all_codes, np.asarray(codes, dtype=np.int64))
            if kind == "K":
                for f in history.FIELDS:
                    cur[f][:] = MISSING
            if len(codes):
                for f in history.FIELDS:
                    cur[f][idx] = np.frombuffer(cols[f], dtype=np.int32)
            gone = cur["floor"] < 0
            for f in history.FIELDS:
                if f != "floor":
                    cur[f][gone] = MISSING
            if d >= since:
                for f in history.FIELDS:
                    m[f][:, j] = cur[f]
                j += 1
        alive = cur["floor"] >= 0
        prev = {int(c): tuple(int(cur[f][i]) for f in history.FIELDS)
                for i, c in zip(np.nonzero(alive)[0], all_codes[alive])}
        return cls(keep, all_codes, m, prev)

    def features(self, codes_today: np.ndarray, today_vals: dict, today: dt.date) -> dict:
        """Trend numbers for today's items (aligned with codes_today).
        today_vals[field]: int arrays aligned with codes_today (cents for prices)."""
        n = len(codes_today)
        out = {}
        if len(self.codes):
            pos = np.clip(np.searchsorted(self.codes, codes_today), 0, len(self.codes) - 1)
            found = self.codes[pos] == codes_today
        else:
            pos, found = np.zeros(n, int), np.zeros(n, bool)

        def mat(f):
            x = np.full((n, len(self.dates)), np.nan)
            if found.any():
                v = self.m[f][pos[found]].astype(float)
                v[v < 0] = np.nan
                x[found] = v
            return x

        # append today as the last column
        floor = np.column_stack([mat("floor"), today_vals["floor"].astype(float)])
        p3 = np.column_stack([mat("p3"), np.where(today_vals["p3"] > 0, today_vals["p3"], np.nan)])
        p3[p3 <= 0] = np.nan
        copies = np.column_stack([mat("copies"), today_vals["copies"].astype(float)])
        sold = np.column_stack([mat("sold"), today_vals["sold"].astype(float)])
        dates = list(self.dates) + [today]
        age = np.array([(today - d).days for d in dates])

        def col_at(x, days_back):
            """value on the latest stored day at least `days_back` days ago"""
            ok = np.nonzero(age >= days_back)[0]
            return x[:, ok[-1]] if len(ok) else np.full(n, np.nan)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            out["days"] = np.sum(~np.isnan(floor), axis=1)
            out["floor_7"], out["floor_14"], out["floor_30"] = col_at(floor, 7), col_at(floor, 14), col_at(floor, 30)
            out["p3_7"] = col_at(p3, 7)
            out["copies_7"], out["copies_14"] = col_at(copies, 7), col_at(copies, 14)
            w30, w90, w14 = age <= 30, age <= 90, age <= 14
            out["p3_med30"] = np.nanmedian(p3[:, w30], axis=1)
            out["p3_med90"] = np.nanmedian(p3[:, w90], axis=1)
            p14 = p3[:, w14]
            cnt14 = np.sum(~np.isnan(p14), axis=1)
            cv = np.nanstd(p14, axis=1) / np.nanmean(p14, axis=1)
            out["p3_cv14"] = np.where(cnt14 >= 5, cv, np.nan)
            out["floor_1"], out["p3_1"], out["copies_1"] = col_at(floor, 1), col_at(p3, 1), col_at(copies, 1)
            out["sold_7"] = np.nansum(sold[:, age < 7], axis=1)
            out["sold_days"] = np.sum(~np.isnan(floor[:, age < 7]), axis=1)
            # days in the last week with any sales estimate in this set (the first stored day has none)
            per_day = np.nansum(sold[:, age < 7], axis=0) if n else np.zeros(0)
            out["set_sold_days"] = int(np.sum(per_day > 0))
            out["sold_3"] = np.nansum(sold[:, age < 3], axis=1)
            out["sold_4to7"] = np.nansum(sold[:, (age >= 3) & (age < 7)], axis=1)
            c7 = copies[:, age <= 7]
            steps = np.diff(c7, axis=1)
            out["copies_down_steps"] = np.sum(steps < 0, axis=1) if steps.shape[1] else np.zeros(n)
        return out

    def item_points(self, code_: int, field: str = "floor"):
        """(day number, euro) points of one item, for the trend projection."""
        i = np.searchsorted(self.codes, code_)
        if i >= len(self.codes) or self.codes[i] != code_:
            return []
        v = self.m[field][i]
        return [(d.toordinal(), x / 100) for d, x in zip(self.dates, v) if x > 0]
