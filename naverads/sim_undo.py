"""자동 되돌리기(홈페이지 ads.js actionEffect · worseThanAccount) 기준 비교. 숫자는 가상 계정, 실제 고객 자료 없음.
실행: python3 naverads/sim_undo.py 보통   (유형: 작은 가게 · 보통 · 큰 곳 · 비싼 상품 · 싼 상품)"""
import numpy as np, sys
TY = {"작은 가게": (3, .02, 40000), "보통": (10, .025, 40000), "큰 곳": (40, .03, 40000), "비싼 상품": (10, .008, 250000), "싼 상품": (25, .06, 15000)}
def run(seed, kind, di, ds, A=2500, I=10):
    r = np.random.default_rng(seed); N = A * I; clk, cvr, aov = TY[kind]; m = .35; T = 119; W = T // 7 + 1
    lam = clk * r.lognormal(0, .7, N); p = cvr * r.lognormal(0, .6, N)
    cpc = cvr * aov * m * r.lognormal(0, .4, N) * .9
    wk = lambda sd, n: np.cumsum(r.normal(0, sd, (n, W)), 1)
    dc = np.repeat(wk(di / 2, N) + np.repeat(wk(ds / 2, A), I, 0), 7, 1)[:, :T]            # 클릭
    dv = np.repeat(wk(di, N) + np.repeat(wk(ds, A), I, 0), 7, 1)[:, :T]                    # 구매율
    L = lam[:, None] * np.exp(dc); P = np.minimum(p[:, None] * np.exp(dv), .5)
    up = r.random(N) < .4
    cc = np.where(up, r.normal(.25, .1, N), r.normal(-.25, .1, N)); cs = cc * r.normal(.75, .5, N)
    c, n = r.poisson(L) * cpc[:, None], r.poisson(L * P)
    c1, n1 = r.poisson(L * np.exp(cc)[:, None]) * cpc[:, None], r.poisson(L * P * np.exp(cs)[:, None])
    c0, n0 = c[:, :28].sum(1), n[:, :28].sum(1); pr0 = (n0 * aov * m - c0) / 28
    keep = np.where(up, pr0 > 0, pr0 <= 0) & (n0 > 0) & (lam > 1)
    td = (L * P * aov * m * (np.exp(cs)[:, None] - 1) - L * cpc[:, None] * (np.exp(cc)[:, None] - 1))[:, 28:]
    tot = lambda x: np.repeat(x.reshape(A, I).sum(1), I)
    def rule(C1, N1, name, last=60, pay=True):
        Cc, Cn = np.cumsum(C1, 1), np.cumsum(N1, 1); done = np.zeros(N, bool); day = np.full(N, 10**6); streak = np.zeros(N)
        for d in range(28, last + 1):
            e = 28 + d; x, y = Cc[:, e-1] - Cc[:, e-29], Cn[:, e-1] - Cn[:, e-29]
            drop = pr0 - (y * aov * m - x) / 28
            w = drop > np.maximum(3000, np.abs(pr0) * .5)
            if "4건" in name: w &= drop > 4 * aov * m / 28
            if "비교군" in name:                                  # 다른 항목의 매출이 줄어든 만큼은 빼고
                o0, o1 = tot(n0) - n0, tot(y) - y; f = np.where(o0 >= 5, np.clip(o1 / np.maximum(1, o0), .2, 1), 1)
                w &= ((n0 * f * aov * m - c0) - (y * aov * m - x)) / 28 > np.maximum(3000, np.abs(pr0) * .5)
                if "확실" in name: w &= (n0 * f - y >= 2.5 * np.sqrt(np.maximum(1, n0 * f + y))) | ((x - c0) / 28 >= .7 * drop)
            elif "확실" in name: w &= (n0 - y >= 2.5 * np.sqrt(np.maximum(1, n0 + y))) | ((x - c0) / 28 >= .7 * drop)
            w &= ~done; day[w] = d; done |= w
        if not pay: return done
        return -np.where(np.arange(91)[None, :] >= day[:, None], td, 0).sum(1)[keep]
    names = ["지금", "4건", "비교군", "비교군+4건", "확실+4건", "비교군+확실"]
    al = lam > 1
    fp = [(rule(c, n, x, 28, False)[al & (n0 > 0)].mean(), rule(c, n, x, 60, False)[al & (n0 > 0)].mean(), rule(c, n, x, 60, False)[al & (pr0 > 0)].mean()) for x in names[:1] + names[-1:]]
    b = rule(c1, n1, "지금"); out = {"지금": (b.mean(), b.std() / len(b)**.5)}
    for x in names[1:]:
        v = rule(c1, n1, x) - b; out[x] = (v.mean(), v.std() / len(v)**.5)
    return fp, out
if __name__ == "__main__":
    k = sys.argv[1]
    for di, ds in ((.12, .05), (.2, .12), (.3, .15)):
        R = [run(s, k, di, ds) for s in (301, 302)]
        fp = np.mean([x[0] for x in R], 0); s = f"{k} 출렁임{di}/{ds} 헛되돌림(28일·60일·흑자) 지금 {fp[0][0]:.0%} {fp[0][1]:.0%} {fp[0][2]:.0%} → 비교군+확실 {fp[1][0]:.0%} {fp[1][1]:.0%} {fp[1][2]:.0%} | 되돌리기 이득: "
        for x in R[0][1]:
            m = np.mean([q[1][x][0] for q in R]); se = np.sqrt(sum(q[1][x][1]**2 for q in R)) / 2
            s += f"{x} {m:+.0f}±{1.96*se:.0f} · "
        print(s, flush=True)
