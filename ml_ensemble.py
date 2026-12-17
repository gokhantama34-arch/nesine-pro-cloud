# -*- coding: utf-8 -*-
"""
NESİNE PRO REEF v20.0 — SAF NUMPY DENETİMLİ MAKİNE ÖĞRENİMİ (RESIDUAL GBDT + RPS-SOFTMAX STACKER)
==================================================================================================
Sıfır dış ML kütüphanesi (yalnızca Android Chaquopy'de gömülü NumPy!) ile profesyonel spor quant
ML hattı:
1) 26 Sızıntısız (Leakage-Free) Özellik Vektörü:
   - Shin+Odds-Ratio Keskin Piyasa Olasılıkları, Shin Insider z, Büro Marjı (Overround)
   - Açılış -> Kapanış Oran Hareketi (Smart Money Steam: log(O_open / O_last))
   - Rakip-Düzeltmeli State-Space Attack/Defense + Kalman Belirsizliği + EMA5/20 Momentumu
   - Glicko-2 Elo + Rating Deviation (RD) + Constantinou-Fenton Pi-Rating
   - Dinlenme Günü Farkı (Rest Days), 14 Günlük Fikstür Yoğunluğu (Congestion) & H2H Geçmişi
   - Lig MLE Karakteristiği (avg_goals, draw_rate, home_adv, ht_goal_share, elit lig)
2) Model A — Residual Multi-Class RPS-Softmax (Differentiable 0.55*RPS + 0.45*LogLoss + L2)
   - Keskin piyasa log-olasılıklarını (`base_margin`) taban alarak yalnızca gerçek +alpha sapmalarını öğrenir.
3) Model B — Pure-NumPy 2. Derece Newton GBDT (XGBoost tarzı L2 yaprak düzenli derinlik-2 ağaçlar)
   - Doğrusal olmayan etkileşimleri yakalar (örn: yorgun ağır favori + negatif oran hareketi = sürpriz riski).
4) Model C — İkili Pazar Uzmanları (`2.5 Üst`, `KG Var`, `1.5 Üst`, `İY 0.5 Üst`)
   - Her pazar için ayrı düzenli Residual Logistic + GBDT kalibratörleri.
5) Katı Kronolojik Walk-Forward (Out-of-Fold) Stacking:
   - Gelecekten veri sızdırmadan en düşük Out-of-Sample RPS + Log-Loss + ECE ağırlıklarını bulur.
"""

import json
import math
import time
import threading
import datetime
import numpy as np

from database import get_conn

_ML_LOCK = threading.Lock()
_ML_CACHE = {"ts": 0.0, "bundle": None}

FEATURE_NAMES = [
    "logit_p1", "logit_px", "logit_p2",
    "shin_z", "overround",
    "mkt_o25", "mkt_kg",
    "move_1", "move_2", "move_o25",
    "ss_p1_diff", "ss_p2_diff", "ss_exp_gd", "ss_exp_tot", "ss_unc", "mom_diff",
    "elo_diff", "elo_rd_sum", "pi_gd",
    "rest_diff", "cong_diff", "h2h_edge", "h2h_goals_delta",
    "lg_avg_goals", "lg_draw_rate", "is_elite",
    "f13_dlh", "f13_dla",
]


def _sigmoid_arr(z):
    zc = np.clip(z, -12.0, 12.0)
    return 1.0 / (1.0 + np.exp(-zc))


def _softmax_rows(logits):
    m = np.max(logits, axis=1, keepdims=True)
    e = np.exp(np.clip(logits - m, -20.0, 20.0))
    return e / np.maximum(1e-12, np.sum(e, axis=1, keepdims=True))


def _logit_scalar(p: float) -> float:
    pc = max(0.015, min(0.985, float(p)))
    return math.log(pc / (1.0 - pc))


def compute_rps_array(probs: np.ndarray, y_idx: np.ndarray) -> float:
    n = len(y_idx)
    if n == 0:
        return 0.0
    y_oh = np.zeros((n, 3), dtype=np.float64)
    y_oh[np.arange(n), y_idx] = 1.0
    c_p = np.cumsum(probs, axis=1)[:, :2]
    c_y = np.cumsum(y_oh, axis=1)[:, :2]
    return float(np.mean(0.5 * np.sum((c_p - c_y) ** 2, axis=1)))


def compute_logloss_array(probs: np.ndarray, y_idx: np.ndarray) -> float:
    n = len(y_idx)
    if n == 0:
        return 0.0
    py = np.clip(probs[np.arange(n), y_idx], 1e-6, 1.0)
    return float(-np.mean(np.log(py)))


def compute_brier_array(probs: np.ndarray, y_idx: np.ndarray) -> float:
    n = len(y_idx)
    if n == 0:
        return 0.0
    y_oh = np.zeros((n, 3), dtype=np.float64)
    y_oh[np.arange(n), y_idx] = 1.0
    return float(np.mean(np.sum((probs - y_oh) ** 2, axis=1)))


def compute_ece_array(probs: np.ndarray, y_idx: np.ndarray) -> float:
    n = len(y_idx)
    if n == 0:
        return 0.0
    pred_cls = np.argmax(probs, axis=1)
    conf = np.max(probs, axis=1)
    hits = (pred_cls == y_idx).astype(np.float64)
    ece = 0.0
    for lo, hi in ((0.30, 0.45), (0.45, 0.55), (0.55, 0.65), (0.65, 0.75), (0.75, 1.01)):
        m = (conf >= lo) & (conf < hi)
        cnt = int(np.sum(m))
        if cnt > 0:
            ece += (cnt / n) * abs(float(np.mean(hits[m])) - float(np.mean(conf[m])))
    return float(ece)


def build_feature_vector(feat_dict: dict) -> np.ndarray:
    return np.array([float(feat_dict.get(k, 0.0) or 0.0) for k in FEATURE_NAMES], dtype=np.float64)


# =========================================================================
# 1. PURE-NUMPY RESIDUAL MULTI-CLASS RPS + LOG-LOSS SOFTMAX META-LEARNER
# =========================================================================

class ResidualRPSSoftmax:
    """
    Keskin piyasa log-olasılıklarını (`base_margin = log(P_shin)`) taban olarak alır ve
    türevlenebilir `0.55 * RPS + 0.45 * LogLoss + L2` hedefiyle artık (residual) ağırlıkları öğrenir.
    """
    def __init__(self, l2_reg: float = 0.045, lr: float = 0.04, epochs: int = 240):
        self.l2_reg = l2_reg
        self.lr = lr
        self.epochs = epochs
        self.mean_ = None
        self.std_ = None
        self.W = None      # (D, 3)
        self.b = None      # (3,)
        self.temp = 1.0    # base_margin ölçek katsayısı

    def fit(self, X: np.ndarray, base_probs: np.ndarray, y_idx: np.ndarray):
        n, d = X.shape
        self.mean_ = np.mean(X, axis=0)
        self.std_ = np.maximum(1e-4, np.std(X, axis=0))
        Xn = np.clip((X - self.mean_) / self.std_, -4.0, 4.0)
        base_log = np.log(np.clip(base_probs, 1e-4, 1.0))

        y_oh = np.zeros((n, 3), dtype=np.float64)
        y_oh[np.arange(n), y_idx] = 1.0
        cy1 = y_oh[:, 0]
        cy12 = y_oh[:, 0] + y_oh[:, 1]

        W = np.zeros((d, 3), dtype=np.float64)
        b = np.zeros(3, dtype=np.float64)
        alpha = 1.0  # base_margin scaling (1 / T)

        # Adam optimizer state
        mW = np.zeros_like(W); vW = np.zeros_like(W)
        mb = np.zeros_like(b); vb = np.zeros_like(b)
        ma = 0.0; va = 0.0
        b1_a, b2_a, eps = 0.9, 0.999, 1e-8

        for t in range(1, self.epochs + 1):
            logits = alpha * base_log + Xn @ W + b
            P = _softmax_rows(logits)

            # 1) Cross-entropy gradient w.r.t. logits: (P - Y) / n
            g_ce = (P - y_oh) / n

            # 2) Exact analytical RPS gradient w.r.t. logits:
            # RPS = 0.5 * ((p1 - y1)^2 + (p1 + p2 - y1 - y2)^2)
            # dRPS/dp1 = (p1 - y1) + (p1 + px - y1 - yx)
            # dRPS/dpx = (p1 + px - y1 - yx)
            # dRPS/dp2 = 0
            e1 = P[:, 0] - cy1
            e12 = (P[:, 0] + P[:, 1]) - cy12
            dP = np.zeros_like(P)
            dP[:, 0] = e1 + e12
            dP[:, 1] = e12
            # Softmax Jacobian: g_rps_k = p_k * (dP_k - sum_j p_j * dP_j)
            dot = np.sum(P * dP, axis=1, keepdims=True)
            g_rps = (P * (dP - dot)) / n

            g_logits = 0.55 * g_rps + 0.45 * g_ce

            gW = Xn.T @ g_logits + self.l2_reg * W
            gb = np.sum(g_logits, axis=0) + (self.l2_reg * 0.5) * b
            ga = float(np.sum(g_logits * base_log)) + 0.05 * (alpha - 1.0)

            mW = b1_a * mW + (1.0 - b1_a) * gW
            vW = b2_a * vW + (1.0 - b2_a) * (gW * gW)
            mb = b1_a * mb + (1.0 - b1_a) * gb
            vb = b2_a * vb + (1.0 - b2_a) * (gb * gb)
            ma = b1_a * ma + (1.0 - b1_a) * ga
            va = b2_a * va + (1.0 - b2_a) * (ga * ga)

            lr_t = self.lr * math.sqrt(1.0 - b2_a ** t) / (1.0 - b1_a ** t)
            W -= lr_t * mW / (np.sqrt(vW) + eps)
            b -= lr_t * mb / (np.sqrt(vb) + eps)
            alpha = max(0.70, min(1.30, alpha - lr_t * ma / (math.sqrt(va) + eps)))
            # Sıfır toplam merkezleme
            b -= np.mean(b)
            W -= np.mean(W, axis=1, keepdims=True)

        self.W = W
        self.b = b
        self.temp = 1.0 / max(0.5, alpha)
        return self

    def predict_proba(self, X: np.ndarray, base_probs: np.ndarray) -> np.ndarray:
        Xn = np.clip((X - self.mean_) / self.std_, -4.0, 4.0)
        base_log = np.log(np.clip(base_probs, 1e-4, 1.0))
        logits = (1.0 / self.temp) * base_log + Xn @ self.W + self.b
        return _softmax_rows(logits)

    def to_dict(self) -> dict:
        return {
            "mean": [round(float(x), 5) for x in self.mean_],
            "std": [round(float(x), 5) for x in self.std_],
            "W": [[round(float(v), 5) for v in row] for row in self.W],
            "b": [round(float(x), 5) for x in self.b],
            "temp": round(float(self.temp), 4),
        }

    @classmethod
    def from_dict(cls, d: dict):
        obj = cls()
        obj.mean_ = np.array(d["mean"], dtype=np.float64)
        obj.std_ = np.array(d["std"], dtype=np.float64)
        obj.W = np.array(d["W"], dtype=np.float64)
        obj.b = np.array(d["b"], dtype=np.float64)
        obj.temp = float(d.get("temp", 1.0))
        return obj


# =========================================================================
# 2. PURE-NUMPY 2. DERECE NEWTON GBDT (XGBoost TARZI DERİNLİK-2 AĞAÇLAR)
# =========================================================================

def _fit_newton_tree_depth2(X: np.ndarray, g: np.ndarray, h: np.ndarray,
                            l2_leaf: float = 15.0, min_child_h: float = 10.0,
                            col_idx: np.ndarray = None, gamma_split: float = 0.08) -> dict:
    """
    XGBoost Newton-step derinlik-2 karar ağacı (en fazla 4 yaprak).
    Split kazancı: 0.5 * [G_L^2/(H_L+lam) + G_R^2/(H_R+lam) - (G_L+G_R)^2/(H_L+H_R+lam)] - gamma
    """
    n, d = X.shape
    cols = col_idx if col_idx is not None else np.arange(d)

    def _leaf_val(idx):
        G = float(np.sum(g[idx]))
        H = float(np.sum(h[idx]))
        return max(-0.55, min(0.55, -G / (H + l2_leaf)))

    def _best_split(idx):
        if len(idx) < 40:
            return None
        G_tot = float(np.sum(g[idx]))
        H_tot = float(np.sum(h[idx]))
        if H_tot < 2.0 * min_child_h:
            return None
        base_score = (G_tot * G_tot) / (H_tot + l2_leaf)
        best_gain = gamma_split
        best_feat = -1
        best_thr = 0.0
        best_mask = None

        X_sub = X[idx]
        g_sub = g[idx]
        h_sub = h[idx]

        for f in cols:
            col = X_sub[:, f]
            qs = np.quantile(col, (0.20, 0.35, 0.50, 0.65, 0.80))
            for thr in np.unique(qs):
                m_l = col <= thr
                cnt_l = int(np.sum(m_l))
                if cnt_l < 20 or (len(idx) - cnt_l) < 20:
                    continue
                H_l = float(np.sum(h_sub[m_l]))
                H_r = H_tot - H_l
                if H_l < min_child_h or H_r < min_child_h:
                    continue
                G_l = float(np.sum(g_sub[m_l]))
                G_r = G_tot - G_l
                gain = 0.5 * ((G_l * G_l) / (H_l + l2_leaf) + (G_r * G_r) / (H_r + l2_leaf) - base_score)
                if gain > best_gain:
                    best_gain = gain
                    best_feat = int(f)
                    best_thr = float(thr)
                    best_mask = m_l
        if best_feat < 0:
            return None
        return best_feat, best_thr, idx[best_mask], idx[~best_mask]

    all_idx = np.arange(n)
    root = _best_split(all_idx)
    if root is None:
        return {"leaf": round(_leaf_val(all_idx), 5)}

    rf, rt, l_idx, r_idx = root
    l_sp = _best_split(l_idx)
    r_sp = _best_split(r_idx)

    l_node = (
        {"f": l_sp[0], "t": round(l_sp[1], 5), "l": {"leaf": round(_leaf_val(l_sp[2]), 5)}, "r": {"leaf": round(_leaf_val(l_sp[3]), 5)}}
        if l_sp is not None else {"leaf": round(_leaf_val(l_idx), 5)}
    )
    r_node = (
        {"f": r_sp[0], "t": round(r_sp[1], 5), "l": {"leaf": round(_leaf_val(r_sp[2]), 5)}, "r": {"leaf": round(_leaf_val(r_sp[3]), 5)}}
        if r_sp is not None else {"leaf": round(_leaf_val(r_idx), 5)}
    )
    return {"f": rf, "t": round(rt, 5), "l": l_node, "r": r_node}


def _eval_tree_batch(tree: dict, X: np.ndarray) -> np.ndarray:
    if "leaf" in tree:
        return np.full(X.shape[0], float(tree["leaf"]), dtype=np.float64)
    m = X[:, tree["f"]] <= tree["t"]
    out = np.empty(X.shape[0], dtype=np.float64)
    if np.any(m):
        out[m] = _eval_tree_batch(tree["l"], X[m])
    if np.any(~m):
        out[~m] = _eval_tree_batch(tree["r"], X[~m])
    return out


def _eval_tree_single(tree: dict, x_vec: np.ndarray) -> float:
    node = tree
    while "leaf" not in node:
        node = node["l"] if x_vec[node["f"]] <= node["t"] else node["r"]
    return float(node["leaf"])


class ResidualGBDT3Way:
    """
    XGBoost Residual Multi-Class GBDT:
    `base_margin = log(P_shin)` üzerinden her turda 3 sınıf için derinlik-2 Newton ağaçları ekler.
    """
    def __init__(self, n_estimators: int = 24, lr: float = 0.045, l2_leaf: float = 18.0,
                 min_child_h: float = 10.0, gamma_split: float = 0.08, seed: int = 2026):
        self.n_estimators = n_estimators
        self.lr = lr
        self.l2_leaf = l2_leaf
        self.min_child_h = min_child_h
        self.gamma_split = gamma_split
        self.seed = seed
        self.trees = []  # list of [tree_c0, tree_c1, tree_c2]

    def fit(self, X: np.ndarray, base_probs: np.ndarray, y_idx: np.ndarray):
        n, d = X.shape
        rng = np.random.default_rng(self.seed)
        logits = np.log(np.clip(base_probs, 1e-4, 1.0)).copy()
        y_oh = np.zeros((n, 3), dtype=np.float64)
        y_oh[np.arange(n), y_idx] = 1.0
        self.trees = []

        for _ in range(self.n_estimators):
            P = _softmax_rows(logits)
            sub_cols = rng.choice(d, size=max(8, int(d * 0.72)), replace=False)
            round_trees = []
            any_split = False
            for k in range(3):
                gk = P[:, k] - y_oh[:, k]
                hk = np.maximum(0.05, P[:, k] * (1.0 - P[:, k]))
                tr = _fit_newton_tree_depth2(
                    X, gk, hk,
                    l2_leaf=self.l2_leaf, min_child_h=self.min_child_h,
                    col_idx=sub_cols, gamma_split=self.gamma_split,
                )
                if "f" in tr:
                    any_split = True
                logits[:, k] += self.lr * _eval_tree_batch(tr, X)
                round_trees.append(tr)
            if not any_split:
                break
            self.trees.append(round_trees)
        return self

    def predict_proba(self, X: np.ndarray, base_probs: np.ndarray) -> np.ndarray:
        logits = np.log(np.clip(base_probs, 1e-4, 1.0)).copy()
        for rt in self.trees:
            for k in range(3):
                logits[:, k] += self.lr * _eval_tree_batch(rt[k], X)
        return _softmax_rows(logits)

    def predict_single(self, x_vec: np.ndarray, base_p: tuple) -> tuple:
        logits = [math.log(max(1e-4, float(p))) for p in base_p]
        for rt in self.trees:
            for k in range(3):
                logits[k] += self.lr * _eval_tree_single(rt[k], x_vec)
        ml = max(logits)
        ex = [math.exp(max(-20.0, min(20.0, lv - ml))) for lv in logits]
        s = sum(ex) or 1.0
        return ex[0] / s, ex[1] / s, ex[2] / s

    def to_dict(self) -> dict:
        return {"lr": self.lr, "trees": self.trees}

    @classmethod
    def from_dict(cls, d: dict):
        obj = cls(lr=float(d.get("lr", 0.045)))
        obj.trees = d.get("trees") or []
        return obj


# =========================================================================
# 3. İKİLİ PAZAR UZMANI (RESIDUAL LOGISTIC + GBDT — 2.5 ÜST, KG VAR, 1.5 ÜST, İY 0.5)
# =========================================================================

class ResidualBinarySpecialist:
    """
    Her ikili pazar (2.5 Üst, KG Var, 1.5 Üst, İY 0.5 Üst) için piyasa/DC taban logit'i üzerine
    L2-düzenli doğrusal + GBDT kalıntı modeli kurar.
    """
    def __init__(self, l2_reg: float = 0.08, n_trees: int = 12, lr_tree: float = 0.05):
        self.l2_reg = l2_reg
        self.n_trees = n_trees
        self.lr_tree = lr_tree
        self.mean_ = None
        self.std_ = None
        self.w = None
        self.b = 0.0
        self.scale = 1.0
        self.trees = []
        self.n_train = 0

    def fit(self, X: np.ndarray, base_p: np.ndarray, y: np.ndarray):
        n, d = X.shape
        self.n_train = n
        self.mean_ = np.mean(X, axis=0)
        self.std_ = np.maximum(1e-4, np.std(X, axis=0))
        Xn = np.clip((X - self.mean_) / self.std_, -4.0, 4.0)
        bp = np.clip(base_p, 0.02, 0.98)
        base_logit = np.log(bp / (1.0 - bp))

        w = np.zeros(d, dtype=np.float64)
        b = 0.0
        scale = 1.0
        lr_lin = 0.04
        mw = np.zeros_like(w); vw = np.zeros_like(w)
        mb = vb = ms = vs = 0.0

        for t in range(1, 181):
            z = scale * base_logit + Xn @ w + b
            p = _sigmoid_arr(z)
            err = (p - y) / n
            gw = Xn.T @ err + self.l2_reg * w
            gb = float(np.sum(err)) + 0.02 * b
            gs = float(np.sum(err * base_logit)) + 0.06 * (scale - 1.0)

            mw = 0.9 * mw + 0.1 * gw; vw = 0.999 * vw + 0.001 * (gw * gw)
            mb = 0.9 * mb + 0.1 * gb; vb = 0.999 * vb + 0.001 * (gb * gb)
            ms = 0.9 * ms + 0.1 * gs; vs = 0.999 * vs + 0.001 * (gs * gs)
            lr_t = lr_lin * math.sqrt(1.0 - 0.999 ** t) / (1.0 - 0.9 ** t)
            w -= lr_t * mw / (np.sqrt(vw) + 1e-8)
            b -= lr_t * mb / (math.sqrt(vb) + 1e-8)
            scale = max(0.65, min(1.35, scale - lr_t * ms / (math.sqrt(vs) + 1e-8)))

        self.w = w
        self.b = float(b)
        self.scale = float(scale)

        # Residual GBDT stage
        z_cur = self.scale * base_logit + Xn @ self.w + self.b
        rng = np.random.default_rng(2027)
        self.trees = []
        for _ in range(self.n_trees):
            p = _sigmoid_arr(z_cur)
            g = p - y
            h = np.maximum(0.05, p * (1.0 - p))
            cols = rng.choice(d, size=max(8, int(d * 0.7)), replace=False)
            tr = _fit_newton_tree_depth2(X, g, h, l2_leaf=20.0, min_child_h=12.0, col_idx=cols, gamma_split=0.10)
            if "f" not in tr:
                break
            z_cur += self.lr_tree * _eval_tree_batch(tr, X)
            self.trees.append(tr)
        return self

    def predict_proba(self, X: np.ndarray, base_p: np.ndarray) -> np.ndarray:
        Xn = np.clip((X - self.mean_) / self.std_, -4.0, 4.0)
        bp = np.clip(base_p, 0.02, 0.98)
        z = self.scale * np.log(bp / (1.0 - bp)) + Xn @ self.w + self.b
        for tr in self.trees:
            z += self.lr_tree * _eval_tree_batch(tr, X)
        return _sigmoid_arr(z)

    def predict_single(self, x_vec: np.ndarray, base_p_val: float) -> float:
        xn = np.clip((x_vec - self.mean_) / self.std_, -4.0, 4.0)
        bp = max(0.02, min(0.98, float(base_p_val)))
        z = self.scale * math.log(bp / (1.0 - bp)) + float(np.dot(xn, self.w)) + self.b
        for tr in self.trees:
            z += self.lr_tree * _eval_tree_single(tr, x_vec)
        z = max(-10.0, min(10.0, z))
        return 1.0 / (1.0 + math.exp(-z))

    def to_dict(self) -> dict:
        return {
            "mean": [round(float(x), 5) for x in self.mean_],
            "std": [round(float(x), 5) for x in self.std_],
            "w": [round(float(x), 5) for x in self.w],
            "b": round(float(self.b), 5),
            "scale": round(float(self.scale), 4),
            "lr_tree": self.lr_tree,
            "trees": self.trees,
            "n_train": self.n_train,
        }

    @classmethod
    def from_dict(cls, d: dict):
        obj = cls(lr_tree=float(d.get("lr_tree", 0.05)))
        obj.mean_ = np.array(d["mean"], dtype=np.float64)
        obj.std_ = np.array(d["std"], dtype=np.float64)
        obj.w = np.array(d["w"], dtype=np.float64)
        obj.b = float(d.get("b", 0.0))
        obj.scale = float(d.get("scale", 1.0))
        obj.trees = d.get("trees") or []
        obj.n_train = int(d.get("n_train", 0))
        return obj


# =========================================================================
# 4. SIZINTISIZ KRONOLOJİK WALK-FORWARD EĞİTİM & STACKING HATTI
# =========================================================================

def train_and_persist_ml_ensemble(conn=None, external_matches=None) -> dict:
    """
    `processed_learning_matches` + (varsa) 2+ yıllık `external_matches` (30.000+ gerçek oranlı maç)
    üzerinden her maçın ÖNCESİNDEKİ (leakage-free) State-Space, Glicko-2 Elo, Pi-Rating, Dinlenme Günü,
    Fikstür Yoğunluğu ve H2H özelliklerini kronolojik çıkarır;
      1) 4-Bloklu Kronolojik Walk-Forward (expanding window) doğrulama yapar
      2) Residual RPS-Softmax + Residual Multi-Class GBDT + Shin Market optimum Stacking ağırlıklarını bulur
      3) İkili Pazar Uzmanlarını (2.5 Üst, KG Var, 1.5 Üst, İY 0.5 Üst) eğitir
      4) `ml_models` tablosuna kompakt JSON olarak kaydeder.
    """
    from quant_engine import devig_consensus, dixon_coles_probabilities, classify_match_tier
    from learning_engine import (
        detect_match_category, detect_league_region, canonical_scoped_team_key,
        canonical_league_key, _step_state_space_pair, _pi_expected_gd, _step_glicko2_elo_pair,
    )

    t0 = time.time()
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    c = conn.cursor()

    # Eğer dış 2-yıllık arşiv verilmeden (telefondaki rutin döngüde) çağrıldıysa ve DB'de
    # zaten 15.000+ maçla eğitilmiş v21 derin ML modeli varsa, küçük bir yerel setle ezme!
    if external_matches is None:
        try:
            c.execute("SELECT version, train_samples FROM ml_models WHERE model_key='MAIN_ENSEMBLE_V20'")
            ex_m = c.fetchone()
            if ex_m and int(ex_m["train_samples"] or 0) >= 15000:
                c.execute("""SELECT COUNT(*) FROM odds_snapshots o
                             JOIN processed_learning_matches p ON o.brid = p.match_uid
                             WHERE o.last_o1 > 1.02 AND o.last_ox > 1.02 AND o.last_o2 > 1.02""")
                local_n = int(c.fetchone()[0] or 0)
                if local_n < 6000:
                    if close_after:
                        conn.close()
                    return {"ok": True, "skipped": True, "reason": f"v21 derin model ({ex_m['train_samples']} maç) korundu"}
        except Exception:
            pass

    # 1) Tüm odds_snapshots kayıtlarını BRID -> row haritasına al
    c.execute("""SELECT match_code, brid, home_team, away_team, league, match_date,
                        open_o1, open_ox, open_o2, open_o25, open_u25, open_kg,
                        last_o1, last_ox, last_o2, last_o25, last_u25, last_kg
                 FROM odds_snapshots
                 WHERE brid IS NOT NULL AND brid != ''
                   AND last_o1 > 1.02 AND last_ox > 1.02 AND last_o2 > 1.02""")
    odds_by_brid = {str(r["brid"]): dict(r) for r in c.fetchall()}
    # v37.0 Kaydedilmiş F13 Veri Ağı sinyallerini maç-öncesi özellik olarak yükle (eski maçlarda 0.0, sıfır gelecek sızıntısı)
    f13_by_brid = {}
    f13_by_mkey = {}
    try:
        for rf in c.execute("""
            SELECT match_key, brid, COALESCE(f13_dlh, 0.0), COALESCE(f13_dla, 0.0)
            FROM simulation_logs
            WHERE ABS(COALESCE(f13_dlh, 0.0)) > 0.001 OR ABS(COALESCE(f13_dla, 0.0)) > 0.001
        """).fetchall():
            pair = (float(rf[2] or 0.0), float(rf[3] or 0.0))
            if rf[1]:
                f13_by_brid[str(rf[1])] = pair
            if rf[0]:
                f13_by_mkey[str(rf[0])] = pair
    except Exception:
        pass
    if len(odds_by_brid) < 120 and not external_matches:
        if close_after:
            conn.close()
        return {"ok": False, "reason": f"Yetersiz oran verisi ({len(odds_by_brid)})"}

    # 2) Tüm bitmiş maçları KRONOLOJİK tara (sıfır gelecek sızıntısı!)
    c.execute("""SELECT match_uid, match_date, league, home, away, ft_score, ht_score
                 FROM processed_learning_matches
                 WHERE ft_score IS NOT NULL AND INSTR(ft_score, '-') > 0
                 ORDER BY match_date ASC, match_uid ASC""")
    db_rows = [dict(r) for r in c.fetchall()]
    all_rows = []
    if external_matches:
        all_rows.extend(external_matches)
    all_rows.extend(db_rows)
    all_rows.sort(key=lambda x: (str(x.get("match_date") or ""), str(x.get("match_uid") or "")))

    ss_map = {}
    elo_map = {}
    pi_map = {}
    lg_stat = {}  # lkey -> [n, tot_g, sum_h, sum_a, draws]
    h2h_map = {}  # (min_k, max_k) -> list of (hk, hg, ag)
    recent_dates = {}  # tk -> list of iso dates

    X_list = []
    base_1x2_list = []
    y_1x2_list = []
    is_nesine_list = []
    y_o25_list = []; base_o25_list = []
    y_kg_list = []; base_kg_list = []
    y_o15_list = []; base_o15_list = []
    y_ht_list = []; base_ht_list = []; ht_mask_idx = []

    for r in all_rows:
        uid = str(r.get("match_uid") or "")
        league = str(r.get("league") or "Genel Lig")
        home = str(r.get("home") or "").strip()
        away = str(r.get("away") or "").strip()
        m_cat = detect_match_category(league, home, away)
        if m_cat == "VIRTUAL" or not home or not away:
            continue
        try:
            hg, ag = [int(z.strip()) for z in str(r.get("ft_score") or "").split("-")[:2]]
        except Exception:
            continue
        if hg < 0 or ag < 0 or hg > 18 or ag > 18:
            continue

        m_dt = str(r.get("match_date") or "")[:10]
        lkey = canonical_league_key(league)
        m_reg = detect_league_region(league)
        hk = canonical_scoped_team_key(home, league, category=m_cat)
        ak = canonical_scoped_team_key(away, league, category=m_cat)
        if not hk or not ak:
            continue

        # Ligin BU MAÇTAN ÖNCEKİ durumu
        ls = lg_stat.get(lkey, [0, 0, 0, 0, 0])
        lg_avg_g = (ls[1] + 10.0 * 2.55) / (ls[0] + 10.0)
        lg_hadv = max(0.06, min(0.44, math.log((ls[2] + 6.0 * 1.44) / (ls[3] + 6.0 * 1.13))))
        lg_draw_r = (ls[4] + 10.0 * 0.255) / (ls[0] + 10.0)
        mu_base = math.log(max(0.75, lg_avg_g * 0.50))

        # EĞER bu maçın canlı Nesine veya 2-yıllık arşiv oran kaydı varsa, MAÇ SONUCUNDAN ÖNCE özellik çıkar!
        snap = odds_by_brid.get(uid)
        is_nesine = True
        if snap is None and r.get("ext_o1"):
            snap = {
                "last_o1": r["ext_o1"], "last_ox": r["ext_ox"], "last_o2": r["ext_o2"],
                "open_o1": r["ext_o1"], "open_ox": r["ext_ox"], "open_o2": r["ext_o2"],
                "last_o25": r.get("ext_o25") or 0.0, "last_u25": r.get("ext_u25") or 0.0,
                "open_o25": r.get("ext_o25") or 0.0, "last_kg": 0.0,
            }
            is_nesine = False
        if snap is not None:
            o1 = float(snap["last_o1"])
            ox = float(snap["last_ox"])
            o2 = float(snap["last_o2"])
            if o1 <= 1.01 or ox <= 1.01 or o2 <= 1.01:
                snap = None
        if snap is not None:
            o1 = float(snap["last_o1"])
            ox = float(snap["last_ox"])
            o2 = float(snap["last_o2"])
            (p1_m, px_m, p2_m), shin_z = devig_consensus([o1, ox, o2])
            # Kaynak marj farkının ağaçları bölmesini önlemek için overround'u normalize kırp
            overround = min(0.25, max(0.03, (1.0 / o1) + (1.0 / ox) + (1.0 / o2) - 1.0)) if is_nesine else 0.18

            o25 = float(snap.get("last_o25") or 0)
            u25 = float(snap.get("last_u25") or 0)
            if o25 > 1.02 and u25 > 1.02:
                po25_m, _ = devig_consensus([o25, u25])[0]
            else:
                po25_m = max(0.32, min(0.72, 0.30 + 0.095 * lg_avg_g))

            kg_o = float(snap.get("last_kg") or 0)
            if kg_o > 1.05:
                kg_no_est = max(1.30, 1.0 / max(0.18, 1.11 - (1.0 / kg_o)))
                pkg_m, _ = devig_consensus([kg_o, kg_no_est])[0]
            else:
                # 1X2 + O2.5 olasılıklarından temiz analitik KG Var tabanı (tüm 30K maçta tutarlı!)
                bal_f = 1.0 - abs(p1_m - p2_m) * 0.45
                pkg_m = max(0.32, min(0.72, 0.24 + 0.52 * po25_m * bal_f))

            # Smart Money Oran Hareketi (log(open / last): pozitif = oran düştü = keskin para girişi!)
            op1 = float(snap.get("open_o1") or o1)
            op2 = float(snap.get("open_o2") or o2)
            op25 = float(snap.get("open_o25") or o25 or 1.85)
            move_1 = max(-0.35, min(0.35, math.log(max(1.02, op1) / max(1.02, o1))))
            move_2 = max(-0.35, min(0.35, math.log(max(1.02, op2) / max(1.02, o2))))
            move_o25 = max(-0.35, min(0.35, math.log(max(1.02, op25) / max(1.02, o25)))) if o25 > 1.02 else 0.0

            # State-Space pre-match beklentisi
            sh = ss_map.get(hk)
            sa = ss_map.get(ak)
            if sh and sa:
                att_h = 0.60 * sh["att_overall"] + 0.40 * sh["att_home"]
                def_a = 0.60 * sa["def_overall"] + 0.40 * sa["def_away"]
                att_a = 0.60 * sa["att_overall"] + 0.40 * sa["att_away"]
                def_h = 0.60 * sh["def_overall"] + 0.40 * sh["def_home"]
                ss_lh = max(0.30, min(3.8, math.exp(mu_base + 0.5 * lg_hadv + att_h - def_a)))
                ss_la = max(0.22, min(3.5, math.exp(mu_base - 0.5 * lg_hadv + att_a - def_h)))
                ss_dc = dixon_coles_probabilities(ss_lh, ss_la, rho=-0.085)
                ss_p1_diff = ss_dc["MS 1"] - p1_m
                ss_p2_diff = ss_dc["MS 2"] - p2_m
                ss_exp_gd = ss_lh - ss_la
                ss_exp_tot = ss_lh + ss_la
                ss_unc = 0.5 * (sh["uncertainty"] + sa["uncertainty"])
                mom_diff = max(-1.5, min(1.5, sh["momentum"] - sa["momentum"]))
            else:
                ss_p1_diff = ss_p2_diff = ss_exp_gd = mom_diff = 0.0
                ss_exp_tot = lg_avg_g
                ss_unc = 0.45

            # Glicko-2 Elo & Pi-Rating pre-match
            eh = elo_map.get(hk, (1500.0, 180.0))
            ea = elo_map.get(ak, (1500.0, 180.0))
            elo_diff = max(-1.5, min(1.5, (eh[0] - ea[0]) / 350.0))
            elo_rd_sum = (eh[1] + ea[1]) / 360.0

            ph_pi = pi_map.get(hk, (0.0, 0.0, 0))
            pa_pi = pi_map.get(ak, (0.0, 0.0, 0))
            pi_gd = max(-1.5, min(1.5, _pi_expected_gd(ph_pi[0], pa_pi[1]))) if (ph_pi[2] >= 2 and pa_pi[2] >= 2) else 0.0

            # Dinlenme Günü (Rest Days) & 14 Gün Fikstür Yoğunluğu
            def _rest_and_cong(tk_id):
                dts = recent_dates.get(tk_id) or []
                if not dts or len(m_dt) != 10:
                    return 6.0, 2.0
                try:
                    cur_d = datetime.date.fromisoformat(m_dt)
                    last_d = datetime.date.fromisoformat(dts[-1])
                    rd = max(1.0, min(14.0, float((cur_d - last_d).days)))
                    c14 = sum(1 for ds in dts[-6:] if 0 < (cur_d - datetime.date.fromisoformat(ds)).days <= 14)
                    return rd, float(c14)
                except Exception:
                    return 6.0, 2.0

            h_rd, h_c14 = _rest_and_cong(hk)
            a_rd, a_c14 = _rest_and_cong(ak)
            rest_diff = max(-1.0, min(1.0, (h_rd - a_rd) / 6.0))
            cong_diff = max(-1.0, min(1.0, (a_c14 - h_c14) / 3.0))

            # H2H Geçmişi
            h2h_k = (hk, ak) if hk < ak else (ak, hk)
            h2h_hist = h2h_map.get(h2h_k) or []
            if h2h_hist:
                pts_h2h = 0.0
                g_h2h = 0.0
                for prev_h, prev_hg, prev_ag in h2h_hist[-6:]:
                    my_g = prev_hg if prev_h == hk else prev_ag
                    op_g = prev_ag if prev_h == hk else prev_hg
                    pts_h2h += 1.0 if my_g > op_g else (-1.0 if my_g < op_g else 0.0)
                    g_h2h += (my_g + op_g)
                h2h_edge = pts_h2h / (len(h2h_hist[-6:]) + 2.0)
                h2h_goals_delta = (g_h2h / len(h2h_hist[-6:])) - lg_avg_g
            else:
                h2h_edge = 0.0
                h2h_goals_delta = 0.0

            tier_i = classify_match_tier(league, home, away)
            is_elite = 1.0 if tier_i.get("coupon_eligible") else 0.0
            f13_pair = f13_by_brid.get(uid)
            if f13_pair is None and f13_by_mkey:
                try:
                    from learning_engine import canonical_team_tokens as _ctt_ml
                    _, _hk_m = _ctt_ml(home)
                    _, _ak_m = _ctt_ml(away)
                    f13_pair = f13_by_mkey.get(f"{m_dt}__{_hk_m}__{_ak_m}")
                except Exception:
                    f13_pair = None
            f13_h_v, f13_a_v = f13_pair if f13_pair else (0.0, 0.0)

            fvec = {
                "logit_p1": _logit_scalar(p1_m),
                "logit_px": _logit_scalar(px_m),
                "logit_p2": _logit_scalar(p2_m),
                "shin_z": shin_z,
                "overround": overround,
                "mkt_o25": po25_m,
                "mkt_kg": pkg_m,
                "move_1": move_1,
                "move_2": move_2,
                "move_o25": move_o25,
                "ss_p1_diff": ss_p1_diff,
                "ss_p2_diff": ss_p2_diff,
                "ss_exp_gd": ss_exp_gd,
                "ss_exp_tot": ss_exp_tot,
                "ss_unc": ss_unc,
                "mom_diff": mom_diff,
                "elo_diff": elo_diff,
                "elo_rd_sum": elo_rd_sum,
                "pi_gd": pi_gd,
                "rest_diff": rest_diff,
                "cong_diff": cong_diff,
                "h2h_edge": h2h_edge,
                "h2h_goals_delta": h2h_goals_delta,
                "lg_avg_goals": lg_avg_g,
                "lg_draw_rate": lg_draw_r,
                "is_elite": is_elite,
                "f13_dlh": f13_h_v,
                "f13_dla": f13_a_v,
            }
            X_list.append(build_feature_vector(fvec))
            base_1x2_list.append((p1_m, px_m, p2_m))
            y_1x2_list.append(0 if hg > ag else (1 if hg == ag else 2))
            is_nesine_list.append(is_nesine)

            tot_g = hg + ag
            y_o25_list.append(1.0 if tot_g >= 3 else 0.0)
            base_o25_list.append(po25_m)
            y_kg_list.append(1.0 if (hg >= 1 and ag >= 1) else 0.0)
            base_kg_list.append(pkg_m)
            # 1.5 Üst tabanı: O2.5 olasılığından Poisson dönüşümü
            p15_base = max(0.45, min(0.94, 1.0 - math.exp(-max(1.3, ss_exp_tot * 0.35 + (1.6 + 2.1 * po25_m) * 0.65)) * (1.0 + max(1.3, ss_exp_tot * 0.35 + (1.6 + 2.1 * po25_m) * 0.65))))
            y_o15_list.append(1.0 if tot_g >= 2 else 0.0)
            base_o15_list.append(p15_base)

            hts = str(r["ht_score"] or "").strip()
            if "-" in hts:
                try:
                    hh, ha = [int(z.strip()) for z in hts.split("-")[:2]]
                    if 0 <= hh <= hg and 0 <= ha <= ag:
                        ht_mask_idx.append(len(X_list) - 1)
                        y_ht_list.append(1.0 if (hh + ha) >= 1 else 0.0)
                        est_tot_m = 1.45 + 2.25 * po25_m
                        base_ht_list.append(max(0.40, min(0.88, 1.0 - math.exp(-0.44 * est_tot_m))))
                except Exception:
                    pass

        # MAÇ BİTTİKTEN SONRA durumları kronolojik güncelle (sıfır sızıntı!)
        ls_cur = lg_stat.setdefault(lkey, [0, 0, 0, 0, 0])
        ls_cur[0] += 1; ls_cur[1] += (hg + ag); ls_cur[2] += hg; ls_cur[3] += ag
        if hg == ag:
            ls_cur[4] += 1

        _step_state_space_pair(ss_map, hk, ak, home, away, hg, ag, m_dt, m_cat, m_reg, mu_base, lg_hadv, 1.0)
        _step_glicko2_elo_pair(elo_map, hk, ak, hg, ag)

        ph_p = list(pi_map.get(hk, (0.0, 0.0, 0)))
        pa_p = list(pi_map.get(ak, (0.0, 0.0, 0)))
        err_pi = (hg - ag) - _pi_expected_gd(ph_p[0], pa_p[1])
        psi_pi = 3.0 * math.log10(1.0 + abs(err_pi))
        d_pi = 0.035 * (psi_pi if err_pi >= 0 else -psi_pi)
        ph_p[0] = max(-3.5, min(3.5, ph_p[0] + d_pi))
        ph_p[1] = max(-3.5, min(3.5, ph_p[1] + 0.70 * d_pi))
        ph_p[2] += 1
        pa_p[1] = max(-3.5, min(3.5, pa_p[1] - d_pi))
        pa_p[0] = max(-3.5, min(3.5, pa_p[0] - 0.70 * d_pi))
        pa_p[2] += 1
        pi_map[hk] = tuple(ph_p)
        pi_map[ak] = tuple(pa_p)

        if len(m_dt) == 10:
            recent_dates.setdefault(hk, []).append(m_dt)
            recent_dates.setdefault(ak, []).append(m_dt)
        h2h_k = (hk, ak) if hk < ak else (ak, hk)
        h2h_map.setdefault(h2h_k, []).append((hk, hg, ag))

    X = np.array(X_list, dtype=np.float64)
    B1 = np.array(base_1x2_list, dtype=np.float64)
    Y1 = np.array(y_1x2_list, dtype=np.int64)
    n_tot = len(Y1)
    if n_tot < 150:
        if close_after:
            conn.close()
        return {"ok": False, "reason": f"Yetersiz eşleşmiş eğitim maçı ({n_tot})"}

    # 3) Katı Kronolojik Walk-Forward (Out-of-Fold) Değerlendirme & Stacking Ağırlık Optimizasyonu
    is_nes_arr = np.array(is_nesine_list, dtype=np.bool_)
    oof_soft = np.zeros_like(B1)
    oof_gbdt = np.zeros_like(B1)
    oof_mask = np.zeros(n_tot, dtype=np.bool_)

    # İlk %40 ısınma, kalan %60 üzerinde 4 genişleyen kronolojik pencere (expanding time-series CV)
    n_splits = 4
    start_val = int(n_tot * 0.40)
    fold_size = max(50, (n_tot - start_val) // n_splits)
    l2_gbdt = 36.0 if n_tot >= 8000 else 22.0
    mch_gbdt = 25.0 if n_tot >= 8000 else 12.0

    for f_i in range(n_splits):
        val_s = start_val + f_i * fold_size
        val_e = n_tot if f_i == n_splits - 1 else min(n_tot, val_s + fold_size)
        if val_s >= n_tot or val_e <= val_s:
            continue
        sm_f = ResidualRPSSoftmax(l2_reg=0.05, lr=0.04, epochs=220).fit(X[:val_s], B1[:val_s], Y1[:val_s])
        gb_f = ResidualGBDT3Way(n_estimators=26, lr=0.04, l2_leaf=l2_gbdt, min_child_h=mch_gbdt, gamma_split=0.12, seed=2026 + f_i).fit(X[:val_s], B1[:val_s], Y1[:val_s])
        oof_soft[val_s:val_e] = sm_f.predict_proba(X[val_s:val_e], B1[val_s:val_e])
        oof_gbdt[val_s:val_e] = gb_f.predict_proba(X[val_s:val_e], B1[val_s:val_e])
        oof_mask[val_s:val_e] = True

    B_oof = B1[oof_mask]
    S_oof = oof_soft[oof_mask]
    G_oof = oof_gbdt[oof_mask]
    Y_oof = Y1[oof_mask]
    N_oof_mask = is_nes_arr[oof_mask]
    has_nes_oof = int(np.sum(N_oof_mask)) >= 300

    # Simpleks üzerinde en iyi konveks Stacking ağırlıklarını (w_shin, w_soft, w_gbdt) bul
    # Eğer gerçek Nesine OOF maçları mevcutsa %65 ağırlıkla gerçek Nesine OOF performansına optimize et!
    best_w = (1.0, 0.0, 0.0)
    best_obj = 1e9
    for ws in range(0, 21):
        w_soft = ws * 0.05
        for wg in range(0, 21 - ws):
            w_gbdt = wg * 0.05
            w_shin = max(0.0, 1.0 - w_soft - w_gbdt)
            P_mix = w_shin * B_oof + w_soft * S_oof + w_gbdt * G_oof
            obj_all = 0.55 * compute_rps_array(P_mix, Y_oof) + 0.35 * compute_logloss_array(P_mix, Y_oof) + 0.10 * compute_ece_array(P_mix, Y_oof)
            if has_nes_oof:
                Pm_n = P_mix[N_oof_mask]
                Yn = Y_oof[N_oof_mask]
                obj_nes = 0.55 * compute_rps_array(Pm_n, Yn) + 0.35 * compute_logloss_array(Pm_n, Yn) + 0.10 * compute_ece_array(Pm_n, Yn)
                obj = 0.35 * obj_all + 0.65 * obj_nes
            else:
                obj = obj_all
            if obj < best_obj:
                best_obj = obj
                best_w = (round(w_shin, 3), round(w_soft, 3), round(w_gbdt, 3))

    P_stack_oof = best_w[0] * B_oof + best_w[1] * S_oof + best_w[2] * G_oof
    shin_metrics = {
        "rps": round(compute_rps_array(B_oof, Y_oof), 5),
        "brier": round(compute_brier_array(B_oof, Y_oof), 5),
        "logloss": round(compute_logloss_array(B_oof, Y_oof), 5),
        "ece_pct": round(compute_ece_array(B_oof, Y_oof) * 100.0, 2),
        "side_acc_pct": round(float(np.mean(np.argmax(B_oof, axis=1) == Y_oof)) * 100.0, 2),
    }
    stack_metrics = {
        "rps": round(compute_rps_array(P_stack_oof, Y_oof), 5),
        "brier": round(compute_brier_array(P_stack_oof, Y_oof), 5),
        "logloss": round(compute_logloss_array(P_stack_oof, Y_oof), 5),
        "ece_pct": round(compute_ece_array(P_stack_oof, Y_oof) * 100.0, 2),
        "side_acc_pct": round(float(np.mean(np.argmax(P_stack_oof, axis=1) == Y_oof)) * 100.0, 2),
    }
    if has_nes_oof:
        stack_metrics["nesine_oof_n"] = int(np.sum(N_oof_mask))
        stack_metrics["nesine_shin_rps"] = round(compute_rps_array(B_oof[N_oof_mask], Y_oof[N_oof_mask]), 5)
        stack_metrics["nesine_stack_rps"] = round(compute_rps_array(P_stack_oof[N_oof_mask], Y_oof[N_oof_mask]), 5)
        stack_metrics["nesine_stack_acc_pct"] = round(float(np.mean(np.argmax(P_stack_oof[N_oof_mask], axis=1) == Y_oof[N_oof_mask])) * 100.0, 2)

    # 4) Nihai Modelleri TÜM veri üzerinde eğit
    final_soft = ResidualRPSSoftmax(l2_reg=0.05, lr=0.04, epochs=240).fit(X, B1, Y1)
    final_gbdt = ResidualGBDT3Way(n_estimators=28, lr=0.04, l2_leaf=l2_gbdt, min_child_h=mch_gbdt, gamma_split=0.12, seed=2026).fit(X, B1, Y1)

    # 5) İkili Pazar Uzmanları + Kronolojik OOF kontrolü
    binary_specs = {}
    binary_metrics = {}
    bin_datasets = [
        ("2.5 Üst", X, np.array(base_o25_list, dtype=np.float64), np.array(y_o25_list, dtype=np.float64)),
        ("KG Var", X, np.array(base_kg_list, dtype=np.float64), np.array(y_kg_list, dtype=np.float64)),
        ("1.5 Üst", X, np.array(base_o15_list, dtype=np.float64), np.array(y_o15_list, dtype=np.float64)),
    ]
    if len(ht_mask_idx) >= 120:
        bin_datasets.append(("İY 0.5 Üst", X[ht_mask_idx], np.array(base_ht_list, dtype=np.float64), np.array(y_ht_list, dtype=np.float64)))

    for mkt_nm, Xb, bp, yb in bin_datasets:
        nb = len(yb)
        sp_cut = int(nb * 0.65)
        mod_val = ResidualBinarySpecialist(l2_reg=0.09, n_trees=10, lr_tree=0.045).fit(Xb[:sp_cut], bp[:sp_cut], yb[:sp_cut])
        p_val = mod_val.predict_proba(Xb[sp_cut:], bp[sp_cut:])
        bp_val = bp[sp_cut:]
        y_val = yb[sp_cut:]

        # En iyi OOF blend (base vs ML specialist)
        best_alpha_b = 0.0
        best_br = 1e9
        for a_step in range(0, 21):
            a_v = a_step * 0.05
            pm = (1.0 - a_v) * bp_val + a_v * p_val
            br = float(np.mean((pm - y_val) ** 2))
            if br < best_br:
                best_br = br
                best_alpha_b = round(a_v, 2)

        base_br = float(np.mean((bp_val - y_val) ** 2))
        base_acc = float(np.mean((bp_val >= 0.5) == (y_val >= 0.5))) * 100.0
        pm_best = (1.0 - best_alpha_b) * bp_val + best_alpha_b * p_val
        ml_acc = float(np.mean((pm_best >= 0.5) == (y_val >= 0.5))) * 100.0

        mod_full = ResidualBinarySpecialist(l2_reg=0.09, n_trees=12, lr_tree=0.045).fit(Xb, bp, yb)
        d_spec = mod_full.to_dict()
        d_spec["blend_alpha"] = best_alpha_b
        binary_specs[mkt_nm] = d_spec
        binary_metrics[mkt_nm] = {
            "n_val": int(len(y_val)),
            "base_brier": round(base_br, 5),
            "ml_brier": round(best_br, 5),
            "base_acc_pct": round(base_acc, 2),
            "ml_acc_pct": round(ml_acc, 2),
            "blend_alpha": best_alpha_b,
        }

    # Özellik önem dereceleri (Softmax ağırlık normları)
    imp_list = sorted(
        [(FEATURE_NAMES[i], round(float(np.linalg.norm(final_soft.W[i])), 4)) for i in range(len(FEATURE_NAMES))],
        key=lambda x: x[1], reverse=True,
    )[:8]

    bundle = {
        "version": "37.0-NeuralGBDT-F13",
        "feature_names": FEATURE_NAMES,
        "stack_weights": {"w_shin": best_w[0], "w_softmax": best_w[1], "w_gbdt": best_w[2]},
        "softmax_1x2": final_soft.to_dict(),
        "gbdt_1x2": final_gbdt.to_dict(),
        "binary_specialists": binary_specs,
    }
    metrics = {
        "train_samples": n_tot,
        "oof_samples": int(np.sum(oof_mask)),
        "elapsed_sec": round(time.time() - t0, 2),
        "stack_weights": bundle["stack_weights"],
        "shin_oof": shin_metrics,
        "ml_stack_oof": stack_metrics,
        "binary_oof": binary_metrics,
        "top_features": imp_list,
    }

    c.execute("""INSERT OR REPLACE INTO ml_models (model_key, version, payload_json, metrics_json, train_samples, updated_at)
                 VALUES ('MAIN_ENSEMBLE_V20', ?, ?, ?, ?, CURRENT_TIMESTAMP)""", (
        bundle["version"],
        json.dumps(bundle, ensure_ascii=False),
        json.dumps(metrics, ensure_ascii=False),
        n_tot,
    ))
    conn.commit()
    if close_after:
        conn.close()

    with _ML_LOCK:
        _ML_CACHE["ts"] = time.time()
        _ML_CACHE["bundle"] = _hydrate_bundle(bundle, metrics)

    return {"ok": True, **metrics}


def _hydrate_bundle(raw_bundle: dict, metrics: dict = None) -> dict:
    soft = ResidualRPSSoftmax.from_dict(raw_bundle["softmax_1x2"])
    gbdt = ResidualGBDT3Way.from_dict(raw_bundle["gbdt_1x2"])
    bins = {}
    for mk, cfg in (raw_bundle.get("binary_specialists") or {}).items():
        spec = ResidualBinarySpecialist.from_dict(cfg)
        bins[mk] = (spec, float(cfg.get("blend_alpha", 0.5)))
    n_feat_saved = int(soft.W.shape[0]) if hasattr(soft, "W") and soft.W is not None else len(FEATURE_NAMES)
    saved_fnames = list(raw_bundle.get("feature_names") or FEATURE_NAMES[:n_feat_saved])
    if len(saved_fnames) != n_feat_saved:
        saved_fnames = list(FEATURE_NAMES[:n_feat_saved])
    return {
        "version": raw_bundle.get("version", "20.0"),
        "feature_names": saved_fnames,
        "stack_weights": raw_bundle.get("stack_weights") or {"w_shin": 0.5, "w_softmax": 0.3, "w_gbdt": 0.2},
        "softmax_1x2": soft,
        "gbdt_1x2": gbdt,
        "binary_specialists": bins,
        "metrics": metrics or {},
    }


def get_loaded_ml_ensemble(force_reload: bool = False):
    now = time.time()
    with _ML_LOCK:
        if not force_reload and _ML_CACHE["bundle"] is not None and (now - _ML_CACHE["ts"]) < 300:
            return _ML_CACHE["bundle"]
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute("SELECT payload_json, metrics_json FROM ml_models WHERE model_key='MAIN_ENSEMBLE_V20'")
        row = c.fetchone()
        conn.close()
        if not row:
            return None
        raw_b = json.loads(row["payload_json"])
        met = json.loads(row["metrics_json"] or "{}")
        hyd = _hydrate_bundle(raw_b, met)
        with _ML_LOCK:
            _ML_CACHE["ts"] = now
            _ML_CACHE["bundle"] = hyd
        return hyd
    except Exception:
        return None


def predict_match_ml(feat_dict: dict, shin_1x2: tuple, base_binary: dict = None) -> dict:
    """
    Tek bir maç için (<0.2 ms) v20.0 ML Stacking tahminlerini üretir:
    - 1X2 olasılıkları: w_shin * Shin + w_softmax * ResidualRPSSoftmax + w_gbdt * ResidualGBDT3Way
    - İkili pazar olasılıkları: 2.5 Üst, KG Var, 1.5 Üst, İY 0.5 Üst
    """
    ens = get_loaded_ml_ensemble()
    base_binary = base_binary or {}
    if ens is None:
        return {"used_ml": False, "p1": shin_1x2[0], "px": shin_1x2[1], "p2": shin_1x2[2], "binary": dict(base_binary)}

    fnames_use = ens.get("feature_names") or FEATURE_NAMES
    x_vec = np.array([float(feat_dict.get(k, 0.0) or 0.0) for k in fnames_use], dtype=np.float64)
    X1 = x_vec.reshape(1, -1)
    B1 = np.array([[max(1e-4, shin_1x2[0]), max(1e-4, shin_1x2[1]), max(1e-4, shin_1x2[2])]], dtype=np.float64)
    B1 /= np.sum(B1)

    p_soft = ens["softmax_1x2"].predict_proba(X1, B1)[0]
    p_gbdt = ens["gbdt_1x2"].predict_single(x_vec, (B1[0, 0], B1[0, 1], B1[0, 2]))

    sw = ens["stack_weights"]
    ws, wsm, wg = float(sw.get("w_shin", 0.5)), float(sw.get("w_softmax", 0.3)), float(sw.get("w_gbdt", 0.2))
    q1 = ws * float(B1[0, 0]) + wsm * float(p_soft[0]) + wg * float(p_gbdt[0])
    qx = ws * float(B1[0, 1]) + wsm * float(p_soft[1]) + wg * float(p_gbdt[1])
    q2 = ws * float(B1[0, 2]) + wsm * float(p_soft[2]) + wg * float(p_gbdt[2])
    qs = max(1e-9, q1 + qx + q2)
    q1, qx, q2 = q1 / qs, qx / qs, q2 / qs

    bin_out = {}
    for mk, (spec, alpha_b) in ens["binary_specialists"].items():
        bp = float(base_binary.get(mk, 0.5))
        if alpha_b > 0.01:
            p_ml = spec.predict_single(x_vec, bp)
            bin_out[mk] = max(0.03, min(0.96, (1.0 - alpha_b) * bp + alpha_b * p_ml))
        else:
            bin_out[mk] = bp

    horizon_consensus = {}
    try:
        from quant_engine import compute_horizon_consensus
        # Uzun ufuk (Klasik Shin + Pi + tarihsel) vs kisa ufuk (form/momentum kaydirilmis GBDT/Softmax)
        form_delta = max(-0.22, min(0.22, float((feat_dict or {}).get("pi_diff", 0.0) or 0.0) * 0.04))
        long_probs = {
            "1": max(0.02, float(B1[0, 0])),
            "X": max(0.02, float(B1[0, 1])),
            "2": max(0.02, float(B1[0, 2])),
            "o25": float(base_binary.get("2.5 Üst", 0.50)),
        }
        s1 = max(0.02, (q1 + float(p_gbdt[0])) * 0.5 + form_delta)
        s2 = max(0.02, (q2 + float(p_gbdt[2])) * 0.5 - form_delta)
        sx = max(0.02, (qx + float(p_gbdt[1])) * 0.5)
        st = max(1e-6, s1 + sx + s2)
        short_probs = {
            "1": s1 / st,
            "X": sx / st,
            "2": s2 / st,
            "o25": float(bin_out.get("2.5 Üst", base_binary.get("2.5 Üst", 0.50))),
        }
        horizon_consensus = compute_horizon_consensus(long_probs, short_probs, min_conf=0.65, goal_min_conf=0.70)
    except Exception:
        horizon_consensus = {}

    return {
        "used_ml": True,
        "p1": q1,
        "px": qx,
        "p2": q2,
        "p_soft": (float(p_soft[0]), float(p_soft[1]), float(p_soft[2])),
        "p_gbdt": p_gbdt,
        "binary": bin_out,
        "stack_weights": sw,
        "horizon_consensus": horizon_consensus,
    }


def get_ml_model_report() -> dict:
    ens = get_loaded_ml_ensemble()
    if not ens:
        return {"trained": False}
    return {"trained": True, "version": ens["version"], **(ens.get("metrics") or {})}
