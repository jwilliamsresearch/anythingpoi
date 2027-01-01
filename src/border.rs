//! Is a point inside the country? Uses Overture's border: the land plus its territorial sea.

use anyhow::{Result, bail};

pub struct Border {
    /// Each part (land, sea) is tested on its own: a point in either is inside.
    parts: Vec<Part>,
}

struct Part {
    y0: f64,
    step: f64,
    bands: Vec<Vec<[f64; 4]>>,
}

const BANDS: usize = 4000;

impl Part {
    fn new(edges: &[[f64; 4]]) -> Self {
        let y0 = edges.iter().map(|e| e[1].min(e[3])).fold(f64::MAX, f64::min);
        let y1 = edges.iter().map(|e| e[1].max(e[3])).fold(f64::MIN, f64::max);
        let step = (y1 - y0).max(1e-9) / BANDS as f64;
        let mut bands = vec![vec![]; BANDS + 1];
        for e in edges {
            let band = |y: f64| (((y - y0) / step) as usize).min(BANDS);
            for b in &mut bands[band(e[1].min(e[3]))..=band(e[1].max(e[3]))] {
                b.push(*e);
            }
        }
        Part { y0, step, bands }
    }

    /// Counts crossings to the east. Odd means inside, which also handles holes and islands.
    fn contains(&self, x: f64, y: f64) -> bool {
        let b = (y - self.y0) / self.step;
        if b < 0.0 || b as usize >= self.bands.len() {
            return false;
        }
        self.bands[b as usize]
            .iter()
            .filter(|[x1, y1, x2, y2]| (y1 > &y) != (y2 > &y) && x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
            .count()
            % 2
            == 1
    }
}

impl Border {
    pub fn from_wkb(shapes: &[Vec<u8>]) -> Result<Self> {
        let mut parts = vec![];
        for s in shapes {
            let mut edges = vec![];
            let mut r = Reader { b: s, at: 0 };
            r.shape(&mut edges)?;
            parts.push(Part::new(&edges));
        }
        if parts.is_empty() {
            bail!("the border file is empty");
        }
        Ok(Border { parts })
    }

    pub fn contains(&self, lon: f64, lat: f64) -> bool {
        self.parts.iter().any(|p| p.contains(lon, lat))
    }
}

struct Reader<'a> {
    b: &'a [u8],
    at: usize,
}

impl Reader<'_> {
    fn take<const N: usize>(&mut self) -> Result<[u8; N]> {
        let Some(s) = self.b.get(self.at..self.at + N) else { bail!("the border shape is cut short") };
        self.at += N;
        Ok(s.try_into()?)
    }

    fn shape(&mut self, edges: &mut Vec<[f64; 4]>) -> Result<()> {
        if self.take::<1>()? != [1] {
            bail!("the border shape isn't little-endian WKB");
        }
        match u32::from_le_bytes(self.take()?) {
            3 => {
                for _ in 0..u32::from_le_bytes(self.take()?) {
                    let mut last: Option<[f64; 2]> = None;
                    for _ in 0..u32::from_le_bytes(self.take()?) {
                        let p = [f64::from_le_bytes(self.take()?), f64::from_le_bytes(self.take()?)];
                        if let Some(l) = last {
                            edges.push([l[0], l[1], p[0], p[1]]);
                        }
                        last = Some(p);
                    }
                }
            }
            6 => {
                for _ in 0..u32::from_le_bytes(self.take()?) {
                    self.shape(edges)?;
                }
            }
            t => bail!("unexpected border shape type {t}"),
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn polygon(rings: &[&[[f64; 2]]]) -> Vec<u8> {
        let mut b = vec![1, 3, 0, 0, 0];
        b.extend((rings.len() as u32).to_le_bytes());
        for r in rings {
            b.extend((r.len() as u32).to_le_bytes());
            r.iter().flatten().for_each(|v| b.extend(v.to_le_bytes()));
        }
        b
    }

    #[test]
    fn inside_outside_and_holes() {
        let outer = [[0., 0.], [10., 0.], [10., 10.], [0., 10.], [0., 0.]];
        let hole = [[4., 4.], [6., 4.], [6., 6.], [4., 6.], [4., 4.]];
        let b = Border::from_wkb(&[polygon(&[&outer, &hole])]).unwrap();
        assert!(b.contains(1., 1.) && b.contains(9.9, 9.9));
        assert!(!b.contains(5., 5.), "in the hole");
        assert!(!b.contains(11., 5.) && !b.contains(5., -1.) && !b.contains(5., 11.));
        assert!(Border::from_wkb(&[vec![1, 3, 0]]).is_err());
    }
}
