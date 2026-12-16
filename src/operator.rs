//! 固定域 GS 差分算子。坐标单位为 m，节点编号为 iz * nr + ir。
//! 边界的磁通常数已从未知量中扣除，外部占位值为零，只对内部节点分解矩阵。
//! 例：let op = Operator::new(grid, &polygon)?; let psi = op.solve(&rhs);

#[derive(Clone, Copy)]
pub struct Grid {
    pub nr: usize,
    pub nz: usize,
    pub r_min: f64,
    pub z_min: f64,
    pub dr: f64,
    pub dz: f64,
}
impl Grid {
    pub fn point(self, k: usize) -> [f64; 2] {
        [
            self.r_min + (k % self.nr) as f64 * self.dr,
            self.z_min + (k / self.nr) as f64 * self.dz,
        ]
    }
}

pub type Point = [f64; 2];

// 水平射线与轮廓相交奇数次表示域内。恰落在线段上的点按 Dirichlet 边界处理。
fn inside([r, z]: Point, polygon: &[Point]) -> bool {
    let mut flag = false;
    for pair in polygon.windows(2) {
        let [a, b] = pair[0];
        let [c, d] = pair[1];
        let cross = (r - a) * (d - b) - (z - b) * (c - a);
        if cross.abs() <= 1e-13 * ((d - b).abs() + (c - a).abs())
            && r >= a.min(c) - 1e-13
            && r <= a.max(c) + 1e-13
            && z >= b.min(d) - 1e-13
            && z <= b.max(d) + 1e-13
        {
            return false;
        }
        if (b > z) != (d > z) && r < a + (z - b) * (c - a) / (d - b) {
            flag = !flag;
        }
    }
    flag
}

// 当模板一端越界，取从当前节点沿 dir 到边界的首次交点，返回原长度的比例。
fn cut([r, z]: Point, [dr, dz]: Point, polygon: &[Point]) -> Result<f64, &'static str> {
    let mut nearest = f64::INFINITY;
    for pair in polygon.windows(2) {
        let [a, b] = pair[0];
        let x = pair[1][0] - a;
        let y = pair[1][1] - b;
        let det = dr * y - dz * x;
        if det == 0.0 {
            continue;
        }
        let t = ((a - r) * y - (b - z) * x) / det;
        let u = ((a - r) * dz - (b - z) * dr) / det;
        if t > 1e-10 && t <= 1.0 + 1e-9 && u >= -1e-9 && u <= 1.0 + 1e-9 {
            nearest = nearest.min(t);
        }
    }
    if !nearest.is_finite() {
        return Err("cut");
    }
    Ok(nearest.clamp(1e-8, 1.0))
}

struct Row {
    node: usize,
    neighbors: [usize; 4],
    coeff: [f64; 4],
    diagonal: f64,
}

pub struct Operator {
    pub grid: Grid,
    pub nodes: Vec<usize>,
    rows: Vec<Row>,
    band: usize,
    lu: Vec<f64>,
}

impl Operator {
    /// 输入均匀网格和按顺序连接的简单多边形。先装配截断五点模板，再做一次带状 LU。
    pub fn new(grid: Grid, boundary: &[Point]) -> Result<Self, &'static str> {
        let Grid { nr, nz, dr, dz, .. } = grid;
        if nr < 5
            || nz < 5
            || nr > 161
            || nz > 193
            || dr <= 0.0
            || dz <= 0.0
            || grid.r_min <= 0.0
            || ![dr, dz, grid.r_min, grid.z_min]
                .iter()
                .all(|x| x.is_finite())
            || boundary.len() < 3
        {
            return Err("grid");
        }
        let mut polygon = boundary.to_vec();
        let [r_max, z_max] = grid.point(nr * nz - 1);
        if polygon
            .iter()
            .any(|&[r, z]| !(r > grid.r_min && r < r_max && z > grid.z_min && z < z_max))
        {
            return Err("domain");
        }
        if polygon.last() != polygon.first() {
            polygon.push(polygon[0]);
        }
        let mut index = vec![usize::MAX; nr * nz];
        let mut nodes = Vec::new();
        for k in 0..nr * nz {
            if inside(grid.point(k), &polygon) {
                index[k] = nodes.len();
                nodes.push(k);
            }
        }
        let n = nodes.len();
        if n < 4 {
            return Err("domain");
        }
        let mut rows = Vec::with_capacity(n);
        let mut band = 0;
        let directions = [[-dr, 0.0], [dr, 0.0], [0.0, -dz], [0.0, dz]];
        for &k in &nodes {
            let p = grid.point(k);
            let r = p[0];
            let neighbors = [k - 1, k + 1, k - nr, k + nr];
            let mut h = [dr, dr, dz, dz];
            for side in 0..4 {
                let j = index[neighbors[side]];
                if j == usize::MAX {
                    h[side] *= cut(p, directions[side], &polygon)?;
                } else {
                    band = band.max(index[k].abs_diff(j));
                }
            }
            // Shortley–Weller 非等距差分，径向另含 -(1/R)∂R，不能用平面拉普拉斯代替。
            let [hm, hp, zm, zp] = h;
            let coeff = [
                (2.0 + hp / r) / (hm * (hm + hp)),
                (2.0 - hm / r) / (hp * (hm + hp)),
                2.0 / (zm * (zm + zp)),
                2.0 / (zp * (zm + zp)),
            ];
            let diagonal = -2.0 / (hm * hp) - (hp - hm) / (r * hm * hp) - 2.0 / (zm * zp);
            rows.push(Row {
                node: k,
                neighbors,
                coeff,
                diagonal,
            });
        }
        // 压缩到内部节点。矩阵仅保存对角线左右各 band 列，边界行的零磁通已消元。
        let width = 2 * band + 1;
        let mut lu = vec![0.0; n * width];
        for (i, row) in rows.iter().enumerate() {
            lu[i * width + band] = row.diagonal;
            for s in 0..4 {
                let j = index[row.neighbors[s]];
                if j != usize::MAX {
                    lu[i * width + band + j - i] = row.coeff[s];
                }
            }
        }
        // 本模板的非对角元为正、对角元为负，Dirichlet 边界约束消除常数零模。
        for k in 0..n {
            let pivot = lu[k * width + band];
            if !pivot.is_finite() || pivot >= 0.0 {
                return Err("pivot");
            }
            let end = n.min(k + band + 1);
            for i in k + 1..end {
                let pos = i * width + band + k - i;
                let scale = lu[pos] / pivot;
                if scale == 0.0 {
                    continue;
                }
                lu[pos] = scale;
                for j in k + 1..end {
                    lu[pos + j - k] -= scale * lu[k * width + band + j - k];
                }
            }
        }
        Ok(Self {
            grid,
            nodes,
            rows,
            band,
            lu,
        })
    }

    /// 输入全网格右端项 -μ₀ R Jφ [T]，输出相对边界的 ψ [Wb/rad]。线性求解复用 LU。
    pub fn solve(&self, rhs: &[f64]) -> Vec<f64> {
        let b = self.band;
        let width = 2 * b + 1;
        let n = self.nodes.len();
        let mut psi = vec![0.0; self.grid.nr * self.grid.nz];
        for (i, &k) in self.nodes.iter().enumerate() {
            let mut value = rhs[k];
            for j in i.saturating_sub(b)..i {
                value -= self.lu[i * width + b + j - i] * psi[self.nodes[j]];
            }
            psi[k] = value;
        }
        for i in (0..n).rev() {
            let k = self.nodes[i];
            for j in i + 1..n.min(i + b + 1) {
                psi[k] -= self.lu[i * width + b + j - i] * psi[self.nodes[j]];
            }
            psi[k] /= self.lu[i * width + b];
        }
        psi
    }

    /// 用未分解的原始差分模板重新计算 Δ*ψ，独立于 LU 内存布局。
    pub fn apply(&self, psi: &[f64]) -> Vec<f64> {
        let mut values = vec![0.0; psi.len()];
        for row in &self.rows {
            let mut y = row.diagonal * psi[row.node];
            for s in 0..4 {
                y += row.coeff[s] * psi[row.neighbors[s]];
            }
            values[row.node] = y;
        }
        values
    }
}
