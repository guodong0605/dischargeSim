//! 通用的轴对称圆环格林函数。输入观测点 [R,Z] 和细丝 [R,Z,匝数,自项半径]，单位 m。
//! 输出 [Br, Bz, ψ]，单位 T/A、T/A、Wb/rad/A。线圈顺序和坐标由上层 JSON 提供。
//! 例：let b = ring([0.0,0.0], [1.0,0.0,1.0,0.001]);

// 算术几何平均迭代同时求第一、二类完全椭圆积分，参数 m=k²。
fn elliptic(m: f64) -> (f64, f64) {
    let (mut a, mut b) = (1.0, (1.0 - m).sqrt());
    let (mut sum, mut weight) = (0.5 * m, 1.0);
    for _ in 0..18 {
        let c = 0.5 * (a - b);
        sum += weight * c * c;
        let next = 0.5 * (a + b);
        b = (a * b).sqrt();
        a = next;
        if c.abs() < 1e-15 {
            break;
        }
        weight *= 2.0;
    }
    let k = std::f64::consts::FRAC_PI_2 / a;
    (k, k * (1.0 - sum))
}

pub fn ring([mut r, z]: [f64; 2], [a, z0, turns, core]: [f64; 4]) -> [f64; 3] {
    let dz = z - z0;
    let mut plus = (r + a).powi(2) + dz * dz;
    if r == 0.0 {
        return [
            0.0,
            2e-7 * std::f64::consts::PI * turns * a * a / (plus * plus.sqrt()),
            0.0,
        ];
    }
    if (4.0 * r * a / plus - 1.0).abs() < 1e-12 {
        // 仅对重合细丝用有限截面偏移，沿用第七章的约定。
        r += core;
        plus = (r + a).powi(2) + dz * dz;
    }
    let m = (4.0 * r * a / plus).min(1.0 - f64::EPSILON);
    let minus = (r - a).powi(2) + dz * dz;
    let root = plus.sqrt();
    let c = turns * 1e-7;
    if m < 1e-4 {
        // 近轴时用级数，避开 K 与 E 两个接近的数相减。
        let q = std::f64::consts::PI / 16.0
            * m
            * m
            * (1.0 + 0.75 * m + 75.0 / 128.0 * m * m + 245.0 / 512.0 * m.powi(3));
        let dq = std::f64::consts::PI / 16.0
            * m
            * (2.0 + 2.25 * m + 300.0 / 128.0 * m * m + 1225.0 / 512.0 * m.powi(3));
        return [
            c * dz / (r * root) * (2.0 * m * dq - q),
            c * ((r + a) / (r * root) * (q - 2.0 * m * dq) + root * m * dq / (r * r)),
            c * root * q,
        ];
    }
    let (k, e) = elliptic(m);
    [
        2.0 * c * dz / (r * root) * ((a * a + r * r + dz * dz) * e / minus - k),
        2.0 * c / root * (k + (a * a - r * r - dz * dz) * e / minus),
        c * root * ((2.0 - m) * k - 2.0 * e),
    ]
}

/// 逐点叠加细丝，不分配 N 个测点 × M 根细丝的临时矩阵。
pub fn response(points: &[f64], sources: &[f64], out: &mut [f64]) {
    for (p, result) in points.chunks_exact(2).zip(out.chunks_exact_mut(3)) {
        result.fill(0.0);
        for s in sources.chunks_exact(4) {
            let b = ring([p[0], p[1]], [s[0], s[1], s[2], s[3]]);
            for j in 0..3 {
                result[j] += b[j];
            }
        }
    }
}
