use super::*;

#[test]
fn branch_preserves_fifo_and_classifies_reversal() {
    let mut w = World::new(17);
    w.bar = Bar::new(START);
    w.submit(1, -3, START, true, Reason::Normal);
    w.submit(2, -3, START, true, Reason::Normal);
    let mut b = w.branch();
    b.submit(3, 4, START, false, Reason::Normal);
    assert_eq!((b.a[1].pos, b.a[2].pos, b.a[3].pos), (-3, -1, 4));
    assert_eq!(w.a[1].pos, 0);
    b.book.cancel(b.a[2].order);
    b.submit(4, -6, START + 3, true, Reason::Normal);
    b.submit(1, 5, START + 3, false, Reason::Normal);
    assert_eq!((b.a[1].pos, b.a[1].avg), (2, (START + 3) as f32));
    assert_eq!(
        (b.bar.close[0], b.bar.loss[0], b.bar.open[0], b.bar.stop[0]),
        (3, 3, 6, 0)
    );
    b.submit(2, 1, START + 3, false, Reason::Guard);
    assert_eq!(b.bar.stop[0], 1);
    b.audit();
}

#[test]
fn windows_agree_with_numpy_reference() {
    let bars: Vec<_> = (0..700)
        .map(|i| {
            let c = START + i * 17 % 29;
            Bar {
                o: c - 1,
                h: c + 3,
                l: c - 2,
                c,
                v: i % 19 + 10,
                ..Bar::default()
            }
        })
        .collect();
    let x = net::features(&bars, 4.);
    let expected = [
        [
            0.25, 0.75, 0.5, -3., 4.25, 0.24748, 0.46188, 8.24379, 0.2625, -0.27252, 4.14286,
            0.03030, -0.75, -2.25, 6.,
        ],
        [
            1.22984, 0.33541, 2.68328, -0.22361, -0.22361, 0.17888, 0.36341, 4.16869, 0.10062,
            -0.06215, 3.15445, 0.01884, 0.59256, -1.00623, 2.68328,
        ],
        [
            0.04564, 0.41079, 1.09545, -0.54772, 0.77594, 0.01812, 0.41759, 1.50510, 0.04793,
            -0.04976, 1.50624, 0.03027, -0.13693, -0.41079, 1.09545,
        ],
    ];
    for (a, b) in x.iter().flatten().zip(expected.iter().flatten()) {
        assert!((a - b).abs() < 0.0005, "{a} vs {b}");
    }
}

#[test]
fn shared_prefix_and_silent_post_window() {
    let mut job = Job {
        seed: 73,
        variant: Variant::Full,
        guards: false,
        loss_only: false,
        protection: 0,
    };
    let dir = Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../models/retail-v2"
    ));
    for code in ["v", "l", "pp", "p", "bu"] {
        let brain = Brain::load(dir, code).unwrap();
        let mut w = World::new(job.seed);
        for _ in 0..5 {
            w.minute(&brain, job, 0);
        }
        let mut b = w.branch();
        w.minute(&brain, job, 0);
        b.minute(&brain, job, 0);
        assert_eq!(
            serde_json::to_string(&w.history).unwrap(),
            serde_json::to_string(&b.history).unwrap()
        );
        b.minute(&brain, job, 90);
        assert!(b.a[0].pos > 0);
        let pos = b.a[0].pos;
        b.minute(&brain, job, 0);
        assert_eq!(pos, b.a[0].pos);
        b.audit();
        job.protection += 5;
    }
}
