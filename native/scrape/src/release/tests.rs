use super::*;

#[test]
fn filename_and_product_keep_different_serial_widths() {
    assert_eq!(filename("865TEST-03201"), Some("865TEST-03201".into()));
    assert_eq!(filename("pchx-702"), Some("PCHX-702".into()));
    assert_eq!(product("865TEST-3201", "865test-03201"), "865TEST-03201");
    assert_eq!(product("865TEST-3202", "865TEST-03201"), "865TEST-3202");
    assert_eq!(product("865TEST-3201", "865TEST-3201A"), "865TEST-3201");
    assert_eq!(product("TEST-3201", "865TEST-03201"), "TEST-3201");
    for raw in [
        "test",
        "865TEST-32.txt",
        "123A-1234",
        "865TEST-03201 PH-123",
        "TEST-1234/12",
        "865TEST-3A",
        "9⚓12-34",
    ] {
        assert!(filename(raw).is_none(), "{raw}");
    }
}

#[test]
fn only_the_verified_product_resolves_a_split_work() {
    let edition = Avbase::new("865TEST-03201", false).unwrap();
    assert_eq!(edition.alias(), "TEST-03201");
    assert!(edition.work("TEST-032-01"));
    for key in ["TEST-032-02", "TEST-032", "TEST-3201", "865TEST-3201"] {
        assert!(!edition.work(key), "{key}");
    }
    assert!(edition.product("865TEST-03201"));
    for pid in [
        "865TEST-3201",
        "TEST-03201",
        "865TEST-03202",
        "865TEST-03201A",
    ] {
        assert!(!edition.product(pid));
    }
    assert!(
        Avbase::new("200GANA-98761", false)
            .unwrap()
            .product("GANA-98761")
    );
    assert!(
        Avbase::new("300MIUM-98763", false)
            .unwrap()
            .product("MIUM-98763")
    );
    assert!(!Avbase::new("390JAC-040", false).unwrap().product("JAC-040"));
    assert!(
        Avbase::new("259LUXU-1514", true)
            .unwrap()
            .product("LUXU-1514")
    );
}

#[test]
fn catalog_selection_is_bounded_and_ambiguous_results_never_pick_the_first() {
    let key = Avbase::new("348NTR-123", false).unwrap();
    let adhoc = |work: &str, product: &str| (work.to_owned(), vec![product.to_owned()]);
    assert_eq!(
        key.select(&[adhoc("NTR-123", "348NTR-123")]),
        Selection::Found(0, vec![0])
    );
    assert_eq!(
        key.select(&[adhoc("NTR-124", "348NTR-123")]),
        Selection::Absent
    );
    assert_eq!(
        key.select(&[adhoc("NTR-123", "NTR-123")]),
        Selection::Mismatch
    );
    assert_eq!(
        key.select(&[
            adhoc("NTR-123", "348NTR-123"),
            adhoc("348NTR-123", "NTR-123")
        ]),
        Selection::Ambiguous
    );
}

#[test]
fn site_formats_keep_the_issuer_suffix_and_full_serial() {
    assert_eq!(content("PCHX-702", "h_011pchx00702"), Some(true));
    for cid in [
        "pchx00703",
        "pchx00702/extra",
        "pchx00702?x=1",
        "pchx00702ai",
        "badpchx00702",
    ] {
        assert_eq!(content("PCHX-702", cid), Some(false), "{cid}");
    }
    assert_eq!(content("IBW-483Z", "ibw00483z"), Some(true));
    assert_eq!(content("MCDV-24", "mcdv00024"), Some(false));
    assert_eq!(Dmm::new("MCDV-24").unwrap().guess(), "mcdv24");
    assert_eq!(content("T28-612", "55t2800612"), None);
    assert_eq!(fc2("fc2-ppv-1234567"), Some("1234567"));
    for s in [
        "FC2-PPV-1234567-1",
        "FC2-",
        "FC2/.../12345",
        "FC2-PPV-１２３４５",
    ] {
        assert_eq!(fc2(s), None);
    }
    assert_eq!(Dmm::new("DANDY-851C").unwrap().guess(), "dandy00851c");
    assert!(Dmm::new("092415-001").is_none());
    assert!(
        Dmm::new("300MIUM-1239")
            .unwrap()
            .matches("300mium01239")
            .is_some()
    );
    assert!(
        Dmm::new("300MIUM-1239")
            .unwrap()
            .matches("3001mium01239")
            .is_none()
    );
    assert!(
        Dmm::new("FKOS-006")
            .unwrap()
            .matches("h_1721fkos00006")
            .is_some()
    );
    let input = [
        "48midv00012ai",
        "midv00127",
        "midv00012",
        "48midv00012",
        "48midv00012",
    ]
    .map(str::to_string);
    assert_eq!(Dmm::new("MIDV-012").unwrap().candidates(&input), [2, 3, 0]);
}

#[test]
fn generated_serial_and_noise_inputs_never_change_issuer_or_cross_a_volume() {
    let mut seed = 0xA11A5_u32;
    for _ in 0..4096 {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        let n = seed % 100000;
        let current = format!("865TEST-{n:05}");
        let next = format!("865TEST-{:05}", (n + 1) % 100000);
        let edition = Avbase::new(&current, false).unwrap();
        assert!(edition.product(&current));
        assert!(!edition.product(&next));
        assert!(!edition.product(&current.replacen("865", "866", 1)));
        assert!(edition.work(&format!("TEST-{:03}-{:02}", n / 100, n % 100)));
        assert_eq!(product(&format!("865TEST-{n:03}"), &current), current);
        let broken = format!("{}⚓{}", &current[..(seed as usize % current.len())], n);
        assert!(Avbase::new(&broken, false).is_none());
        assert!(Dmm::new(&broken).is_none());
        assert!(filename(&broken).is_none());
    }
}
