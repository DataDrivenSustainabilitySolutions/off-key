//! Half-Space Trees: how rarely the latest window visited the region of the
//! feature space a value falls in. A port of aberrant's `HalfSpaceTrees`,
//! with numpy's random generator, so the same seed builds the same trees.

mod numpy;

use aberration_guest::prelude::*;
use numpy::Pcg64;

/// The most nodes all trees may have together: they are built on the first
/// value, within one tick's fuel.
const MAX_NODES: usize = 16_383;

#[derive(Serialize, Deserialize)]
pub struct HalfSpaceTrees {
    n_trees: usize,
    height: usize,
    window_size: usize,
    rng: Pcg64,
    /// Every tree's nodes, each tree in pre-order; empty until the first
    /// value, which fixes the number of features.
    nodes: Vec<Node>,
    /// Where each tree's root is in `nodes`.
    roots: Vec<usize>,
    features: usize,
    samples_in_window: usize,
    reference_window_size: usize,
}

#[derive(Serialize, Deserialize)]
struct Node {
    /// The feature and threshold of a split; a leaf has none.
    split: Option<(usize, f64, usize, usize)>,
    /// Mass in the window being learned, and in the reference window.
    l_mass: u64,
    r_mass: u64,
}

impl Component for HalfSpaceTrees {
    fn card() -> Card {
        Card {
            title: "Half-space trees".into(),
            description: "Builds random trees that halve the feature space again and again, \
                          and counts how many values of the last window fell in each part. A \
                          value in a part the window rarely visited scores near 1. Features \
                          should lie in 0 to 1; scale them first. Gives nothing until the first \
                          window is complete; a tick with any feature missing is skipped. The \
                          seed fixes the trees, the same as aberrant with that seed."
                .into(),
            role: Role::Model,
            category: "half-space-trees".into(),
            version: env!("CARGO_PKG_VERSION").into(),
            inputs: vec![port(
                "x",
                "The features to score, each in 0 to 1.",
                PortType::Features,
                Shape::Joint,
            )],
            outputs: vec![port(
                "score",
                "1 minus the depth-weighted mass of the window where x falls, as a share of the most there can be; 0 to 1.",
                PortType::Score,
                Shape::Joint,
            )],
            settings: vec![
                SettingSpec {
                    name: "n_trees".into(),
                    description: "How many trees vote. All trees together may have at most \
                                  16,383 nodes; a tree of height h has 2^(h+1) - 1."
                        .into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 1,
                        max: 32,
                        default: 10,
                    }),
                },
                SettingSpec {
                    name: "height".into(),
                    description: "How many times each tree halves the space.".into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 1,
                        max: 13,
                        default: 8,
                    }),
                },
                SettingSpec {
                    name: "window_size".into(),
                    description: "How many values make one window of mass.".into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 1,
                        max: 1_000_000,
                        default: 250,
                    }),
                },
                SettingSpec {
                    name: "seed".into(),
                    description: "Where the random trees come from; the same seed gives the \
                                  same trees."
                        .into(),
                    kind: SettingKind::Integer(IntegerRange {
                        min: 0,
                        max: (1 << 53) - 1,
                        default: 0,
                    }),
                },
            ],
            learns: false,
        }
    }

    fn init(settings: &Settings) -> Result<Self, Failure> {
        let (n_trees, height) = (
            settings.integer("n_trees") as usize,
            settings.integer("height") as usize,
        );
        let nodes = n_trees * ((1 << (height + 1)) - 1);
        if nodes > MAX_NODES {
            return Err(failure(
                "too-many-nodes",
                format!(
                    "{n_trees} trees of height {height} have {nodes} nodes; at most {MAX_NODES} \
                     fit in one tick's budget, so use fewer trees or a lower height"
                ),
            ));
        }
        Ok(HalfSpaceTrees {
            n_trees,
            height,
            window_size: settings.integer("window_size") as usize,
            rng: Pcg64::from_seed(settings.integer("seed") as u64),
            nodes: Vec::new(),
            roots: Vec::new(),
            features: 0,
            samples_in_window: 0,
            reference_window_size: 0,
        })
    }

    fn step(&mut self, tick: &Tick) -> Result<Outputs, Failure> {
        let x = match tick.inputs.first() {
            Some(Some(PortValue::Vector(x))) => x,
            Some(None) | None => return Ok(vec![None]),
            Some(Some(_)) => return Err(failure("wrong-input", "x should carry a vector")),
        };
        if self.roots.is_empty() {
            if x.is_empty() {
                return Err(failure("no-features", "x has no features"));
            }
            self.features = x.len();
            self.build();
        } else if x.len() != self.features {
            return Err(failure(
                "features-changed",
                format!("x has {} features; it had {}", x.len(), self.features),
            ));
        }
        let score = (self.reference_window_size > 0).then(|| self.score(x));
        self.learn_value(x);
        Ok(vec![score.map(PortValue::Number)])
    }
}

impl HalfSpaceTrees {
    /// The random work space of each tree and its midpoint splits, drawing
    /// from the generator in the order aberrant does.
    fn build(&mut self) {
        for _ in 0..self.n_trees {
            let mut lower = Vec::with_capacity(self.features);
            let mut upper = Vec::with_capacity(self.features);
            for _ in 0..self.features {
                let center = self.rng.uniform();
                let half_width = 2.0 * center.max(1.0 - center);
                lower.push(center - half_width);
                upper.push(center + half_width);
            }
            let root = self.grow(&mut lower, &mut upper, 0);
            self.roots.push(root);
        }
    }

    /// One subtree over the box from `lower` to `upper`, which it changes
    /// on the way down and puts back on the way up.
    fn grow(&mut self, lower: &mut [f64], upper: &mut [f64], depth: usize) -> usize {
        let at = self.nodes.len();
        self.nodes.push(Node {
            split: None,
            l_mass: 0,
            r_mass: 0,
        });
        if depth >= self.height {
            return at;
        }
        let feature = self.rng.integers(self.features as u64) as usize;
        let threshold = (lower[feature] + upper[feature]) / 2.0;
        let above = std::mem::replace(&mut upper[feature], threshold);
        let left = self.grow(lower, upper, depth + 1);
        upper[feature] = above;
        let below = std::mem::replace(&mut lower[feature], threshold);
        let right = self.grow(lower, upper, depth + 1);
        lower[feature] = below;
        self.nodes[at].split = Some((feature, threshold, left, right));
        at
    }

    fn child(&self, node: usize, x: &[f64]) -> usize {
        let (feature, threshold, left, right) = self.nodes[node].split.expect("a split");
        if x[feature] < threshold { left } else { right }
    }

    fn learn_value(&mut self, x: &[f64]) {
        for tree in 0..self.roots.len() {
            let mut node = self.roots[tree];
            for _ in 0..self.height {
                self.nodes[node].l_mass += 1;
                node = self.child(node, x);
            }
            self.nodes[node].l_mass += 1;
        }
        self.samples_in_window += 1;
        if self.samples_in_window >= self.window_size {
            self.reference_window_size = self.samples_in_window;
            for node in &mut self.nodes {
                node.r_mass = node.l_mass;
                node.l_mass = 0;
            }
            self.samples_in_window = 0;
        }
    }

    fn score(&self, x: &[f64]) -> f64 {
        let size_limit = 0.1 * self.window_size as f64;
        let mut total = 0.0;
        for &root in &self.roots {
            let (mut node, mut weight) = (root, 1u64);
            for _ in 0..self.height {
                if self.nodes[node].r_mass as f64 <= size_limit {
                    break;
                }
                node = self.child(node, x);
                weight += weight;
            }
            total += (self.nodes[node].r_mass * weight) as f64;
        }
        let max_score = (self.n_trees * self.reference_window_size) as u64 * (1u64 << self.height);
        (1.0 - total / max_score as f64).clamp(0.0, 1.0)
    }
}

component!(HalfSpaceTrees);

#[cfg(test)]
mod tests {
    use super::*;

    fn trees(window_size: i64) -> HalfSpaceTrees {
        let given = vec![
            Setting {
                name: "window_size".into(),
                value: SettingValue::Integer(window_size),
            },
            Setting {
                name: "seed".into(),
                value: SettingValue::Integer(42),
            },
        ];
        HalfSpaceTrees::init(&Settings::check(&HalfSpaceTrees::card().settings, given).unwrap())
            .unwrap()
    }

    fn score(trees: &mut HalfSpaceTrees, x: &[f64]) -> Option<f64> {
        let tick = Tick {
            time: 0,
            inputs: vec![Some(PortValue::Vector(x.to_vec()))],
        };
        match trees.step(&tick).unwrap().remove(0) {
            Some(PortValue::Number(s)) => Some(s),
            None => None,
            Some(_) => panic!("not a number"),
        }
    }

    #[test]
    fn a_value_far_from_the_window_scores_higher() {
        let mut t = trees(50);
        for i in 0..100 {
            let x = 0.4 + 0.002 * (i % 10) as f64;
            let got = score(&mut t, &[x, x]);
            assert_eq!(got.is_some(), i >= 50, "tick {i}");
        }
        let usual = score(&mut t, &[0.41, 0.41]).unwrap();
        let rare = score(&mut t, &[0.95, 0.05]).unwrap();
        assert!(rare > usual, "{rare} vs {usual}");
        assert!((0.0..=1.0).contains(&rare));
    }

    #[test]
    fn the_number_of_features_may_not_change() {
        let mut t = trees(5);
        score(&mut t, &[0.1, 0.2]);
        let tick = Tick {
            time: 0,
            inputs: vec![Some(PortValue::Vector(vec![0.1]))],
        };
        assert_eq!(
            t.step(&tick).err().unwrap().message,
            "x has 1 features; it had 2"
        );
    }

    #[test]
    fn too_many_nodes_are_refused() {
        let given = vec![
            Setting {
                name: "n_trees".into(),
                value: SettingValue::Integer(32),
            },
            Setting {
                name: "height".into(),
                value: SettingValue::Integer(9),
            },
        ];
        let settings = Settings::check(&HalfSpaceTrees::card().settings, given).unwrap();
        assert_eq!(
            HalfSpaceTrees::init(&settings).err().unwrap().message,
            "32 trees of height 9 have 32736 nodes; at most 16383 fit in one tick's budget, so use fewer trees or a lower height"
        );
    }

    #[test]
    fn every_tree_is_complete() {
        let mut t = trees(5);
        score(&mut t, &[0.1, 0.2, 0.3]);
        assert_eq!(t.nodes.len(), 10 * ((1 << 9) - 1));
    }
}
