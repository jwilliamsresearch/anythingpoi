//! Cleans names, phone numbers, websites and addresses so two sources can be compared.

use std::collections::HashMap;

/// Empty, blank and placeholder text is missing, never "filled in".
pub fn present(s: Option<&str>) -> Option<String> {
    let s = s?.trim();
    let low = s.to_ascii_lowercase();
    (!s.is_empty() && !matches!(low.as_str(), "nan" | "none" | "null" | "n/a" | "-" | "unknown")).then(|| s.to_string())
}

/// A shop really can be called NAN or Null. Words like that are kept as a name when its own website has the same one.
pub fn name_from_site(name: &str, sites: &[String]) -> Option<String> {
    let name = name.trim();
    let word = name.to_ascii_lowercase();
    (word.len() > 2
        && word.chars().all(|c| c.is_ascii_alphabetic())
        && sites.iter().filter_map(|s| site_key(s)).any(|(host, _)| host.split('.').next() == Some(&word)))
    .then(|| name.to_string())
}

const LEGAL: &[&str] = &[
    "bv", "nv", "vof", "cv", "gmbh", "ag", "kg", "ug", "ev", "ltd", "limited", "llc", "inc", "corp", "plc", "pty",
    "bvba", "sprl", "sarl", "sa", "as", "sti",
];
const JOINERS: &[&str] = &["and", "en", "und", "et", "ve", "the", "de", "het", "der", "die", "das"];

/// Lower case, plain letters, no punctuation, no company form, no joining words.
pub fn tokens(name: &str) -> Vec<String> {
    let plain = deunicode::deunicode(name).to_lowercase();
    // B.V. -> bv, O'Neill -> oneill, but a-b -> a b
    let plain: String = plain.chars().filter(|c| !matches!(c, '.' | '\'' | '`')).collect();
    let all: Vec<String> =
        plain.split(|c: char| !c.is_ascii_alphanumeric()).filter(|t| !t.is_empty()).map(String::from).collect();
    let short: Vec<String> = all
        .iter()
        .enumerate()
        .filter(|(i, t)| !JOINERS.contains(&t.as_str()) && !(*i > 0 && LEGAL.contains(&t.as_str())))
        .map(|(_, t)| t.clone())
        .collect();
    if short.is_empty() { all } else { short }
}

/// The last nine digits: the same whether written +31 20 123 4567, 0031 20... or 020...
pub fn phone_key(s: &str) -> Option<u64> {
    let digits: Vec<u64> = s.chars().filter_map(|c| c.to_digit(10)).map(u64::from).collect();
    if digits.len() < 9 || digits.len() > 16 {
        return None;
    }
    let key = digits[digits.len() - 9..].iter().fold(0, |a, d| a * 10 + d);
    (key != 0).then_some(key)
}

/// The countries covered, and for each: its calling code, and the numbers that belong to a place and not a person.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Country {
    Au,
    Ca,
    De,
    Gb,
    Nl,
    Tr,
}

impl Country {
    pub const ALL: [(Country, &str, &str); 6] = [
        (Country::Au, "AU", "61"),
        (Country::Ca, "CA", "1"),
        (Country::De, "DE", "49"),
        (Country::Gb, "GB", "44"),
        (Country::Nl, "NL", "31"),
        (Country::Tr, "TR", "90"),
    ];

    pub fn from_code(s: &str) -> Option<Self> {
        Self::ALL.iter().find(|c| c.1.eq_ignore_ascii_case(s)).map(|c| c.0)
    }

    /// `n` is the number after the calling code. Lists what is allowed, so anything unexpected is left out.
    fn is_public(self, n: &str) -> bool {
        let starts = |list: &[&str]| list.iter().any(|p| n.starts_with(p));
        let digits = n.len();
        match self {
            // Area codes, and 085/088 business lines. Not 06 (mobile), 084/087 (personal) or 097 (machines).
            Country::Nl => digits == 9 && starts(&["1", "2", "3", "4", "5", "7", "85", "88"]),
            // 01 and 02 areas, 03 and 08 services. Not 07 (mobile, personal, pagers).
            Country::Gb => digits == 10 && starts(&["1", "2", "3", "80", "84", "87"]),
            // Area codes start 2 to 9, and 0800. Not 015, 016, 017 (mobile), 032 or 0700 (personal), 0900.
            Country::De => {
                (7..=11).contains(&digits)
                    && starts(&["2", "3", "4", "5", "6", "7", "8", "9"])
                    && !starts(&["32", "31", "700", "900", "701"])
            }
            // Area codes 2 to 4, and 0800/0850 lines. Not 05 (mobile).
            Country::Tr => digits == 10 && starts(&["2", "3", "4", "800", "850"]),
            // 02, 03, 07, 08 areas, and 1300/1800. Not 04 or 05 (mobile).
            Country::Au => {
                (digits == 9 && starts(&["2", "3", "7", "8"])) || (digits == 10 && starts(&["1300", "1800"]))
            }
            // Mobiles share area codes with everything else here, so only toll-free numbers are certain.
            Country::Ca => digits == 10 && starts(&["800", "833", "844", "855", "866", "877", "888"]),
        }
    }
}

/// A number that can be published, as +31201234567. None for a mobile or personal number, for one that can't be told
/// apart from those, and for a number from a country not listed above.
pub fn public_phone(s: &str, country: Country) -> Option<String> {
    let s = s.trim().replace("(0)", "");
    if s.contains(char::is_alphabetic) {
        return None;
    }
    let digits: String = s.chars().filter(char::is_ascii_digit).collect();
    let here = Country::ALL.iter().find(|c| c.0 == country)?;
    let abroad = if s.starts_with('+') { Some(digits.as_str()) } else { digits.strip_prefix("00") };
    let (c, rest) = match abroad {
        Some(d) => Country::ALL.iter().find_map(|c| d.strip_prefix(c.2).map(|rest| (c, rest)))?,
        // Without a + it may still carry the calling code: 31201234567, 1-800-555-0199.
        None => match digits.strip_prefix(here.2).filter(|r| here.0.is_public(r) && !digits.starts_with('0')) {
            Some(rest) if digits.len() > 9 && !(here.0 == Country::De && digits.len() < 12) => (here, rest),
            _ => (here, digits.as_str()),
        },
    };
    let rest = rest.strip_prefix('0').unwrap_or(rest);
    c.0.is_public(rest).then(|| format!("+{}{rest}", c.2))
}

const SOCIAL: &[&str] = &[
    "facebook.com",
    "fb.com",
    "fb.me",
    "instagram.com",
    "linkedin.com",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "wa.me",
    "whatsapp.com",
    "t.me",
    "snapchat.com",
    "pinterest.com",
    "youtube.com",
    "linktr.ee",
    "wsend.co",
    "wa.link",
    "walink.co",
    "iwtsp.com",
    "wasap.my",
    "m.me",
];

/// These count wherever they appear, since real data has facebook.com.tr, facebook.comtr and one address inside another.
const SOCIAL_NAMES: &[&str] = &[
    "facebook.",
    "instagram.",
    "linkedin.",
    "twitter.",
    "tiktok.",
    "whatsapp.",
    "snapchat.",
    "pinterest.",
    "youtube.",
    "/wa.me",
    ".wa.me",
    "//fb.com",
    "//fb.me",
];

/// A website that can be published, without tracking. None for an email address or a social media page, which may be
/// somebody's own.
pub fn public_site(s: &str) -> Option<String> {
    let s = s.trim().split(['?', '#']).next()?;
    let (host, _) = site_key(s)?;
    let host = host.split(':').next()?;
    if s.contains('@')
        || s.contains(char::is_whitespace)
        || SOCIAL.iter().any(|d| host == *d || host.ends_with(&format!(".{d}")))
    {
        return None;
    }
    let low = s.to_ascii_lowercase();
    // Without accents, so that İnstagram is caught too.
    let plain = deunicode::deunicode(s).to_ascii_lowercase();
    if host.starts_with("fb.com") || host.starts_with("wa.me") || SOCIAL_NAMES.iter().any(|n| plain.contains(n)) {
        return None;
    }
    if low.starts_with("http://") || low.starts_with("https://") {
        Some(s.to_string())
    } else {
        (!low.contains("://")).then(|| format!("https://{s}"))
    }
}

/// Runs of digits as (start, end), leaving out dates such as 12.4.1945 and 2013-06-26.
fn digit_groups(s: &str) -> Vec<(usize, usize)> {
    let b = s.as_bytes();
    let mut g: Vec<(usize, usize)> = vec![];
    for (i, _) in b.iter().enumerate().filter(|(_, c)| c.is_ascii_digit()) {
        match g.last_mut() {
            Some(l) if l.1 == i => l.1 = i + 1,
            _ => g.push((i, i + 1)),
        }
    }
    let len = |x: (usize, usize)| x.1 - x.0;
    let mut keep = vec![true; g.len()];
    for (i, w) in g.windows(3).enumerate() {
        let (a, b) = (&s[w[0].1..w[1].0], &s[w[1].1..w[2].0]);
        let small = |x: (usize, usize), most: u32| {
            len(x) <= 2 && s[x.0..x.1].parse::<u32>().is_ok_and(|v| (1..=most).contains(&v))
        };
        let year = len(w[2]) == 2 || (len(w[2]) == 4 && matches!(&s[w[2].0..w[2].0 + 2], "17" | "18" | "19" | "20"));
        if a == b && matches!(a, "." | "/" | "-") && small(w[0], 31) && small(w[1], 12) && year {
            keep[i..i + 3].fill(false);
        }
    }
    // 2013-06-26
    for (i, w) in g.windows(3).enumerate() {
        let gap = |a: usize, b: usize| matches!(&s[a..b], "-" | "/" | ".");
        let two = |x: (usize, usize), most: u32| {
            len(x) == 2 && s[x.0..x.1].parse::<u32>().is_ok_and(|v| (1..=most).contains(&v))
        };
        let year = len(w[0]) == 4 && matches!(&s[w[0].0..w[0].0 + 2], "19" | "20");
        if year && gap(w[0].1, w[1].0) && gap(w[1].1, w[2].0) && two(w[1], 12) && two(w[2], 31) {
            keep[i..i + 3].fill(false);
        }
    }
    g.into_iter().zip(keep).filter(|x| x.1).map(|x| x.0).collect()
}

/// Is this run of digits a phone number, of any sort and from any country? `sizes` is how it was spaced out.
fn is_phone(n: &str, sizes: &[usize], plus: bool, country: Country) -> bool {
    let d = n.len();
    let first = n.as_bytes()[0];
    if n.bytes().all(|c| c == first) {
        return false;
    }
    if plus {
        return (8..=15).contains(&d);
    }
    if let Some(rest) = n.strip_prefix("00") {
        return (11..=15).contains(&d) && !rest.starts_with('0');
    }
    if first == b'0' {
        // Small German towns have short numbers: 05502 123.
        return (9..=if country == Country::De { 13 } else { 12 }).contains(&d)
            || (country == Country::De && d == 8 && sizes.len() == 2 && matches!(sizes[0], 4 | 5));
    }
    // 416 555 0123, as written in North America and, without its 0, in Türkiye.
    let spaced =
        |s: &[usize], n: &str| matches!(s, [3, 3, 4] | [3, 7] | [6, 4] | [3, 3, 2, 2]) && n.as_bytes()[0] >= b'2';
    if spaced(sizes, n) || (d == 11 && first == b'1' && sizes[0] == 1 && spaced(&sizes[1..], &n[1..])) {
        return true;
    }
    let code = Country::ALL.iter().find(|c| c.0 == country).map_or("", |c| c.2);
    let whole = sizes.len() == 1;
    match country {
        Country::Ca => {
            whole
                && ((d == 10 && first >= b'2' && n.as_bytes()[3] >= b'2')
                    || (d == 11 && first == b'1' && n.as_bytes()[1] >= b'2'))
        }
        Country::Au if d == 10 && (n.starts_with("1300") || n.starts_with("1800")) => true,
        Country::Au if whole && d == 9 && first == b'4' => true,
        Country::Nl if whole && d == 9 && first == b'6' => true,
        Country::Gb if whole && d == 10 && first == b'7' => true,
        Country::De if whole && matches!(d, 10 | 11) && matches!(&n[..2], "15" | "16" | "17") => true,
        Country::Tr if d == 10 && ((whole && matches!(first, b'2'..=b'5')) || (sizes[0] == 3 && first == b'5')) => true,
        _ => matches!(d, 11 | 12) && n.strip_prefix(code).is_some_and(|r| !r.starts_with('0')) && sizes[0] != 1,
    }
}

/// Words that come just before a phone number.
const TELEPHONE: &[&str] = &[
    "tel",
    "telefon",
    "telefoon",
    "telephone",
    "telefonisch",
    "phone",
    "handy",
    "mobil",
    "mobile",
    "gsm",
    "whatsapp",
    "fax",
];

/// Where phone numbers are in some text.
fn phones_in(s: &str, country: Country) -> Vec<(usize, usize)> {
    if s.bytes().filter(u8::is_ascii_digit).count() < 5 {
        return vec![];
    }
    let g = digit_groups(s);
    let near = |a: usize, b: usize| {
        let gap = &s[a..b];
        gap.chars().count() <= 4
            && gap.chars().all(|c| c.is_whitespace() || "()-./\u{2010}\u{2011}\u{2012}\u{2013}\u{2014}_*".contains(c))
    };
    let (mut out, mut i) = (vec![], 0);
    while i < g.len() {
        let before = s[..g[i].0].trim_end_matches(['(', ' ']);
        let plus = before.ends_with('+') || before.ends_with('\u{ff0b}');
        // Q132497073 is a Wikidata id, and M0.45.1048 a code. But whatsapp5321234567 is a phone number, and so is
        // O5321234567, with a letter for its first digit.
        let letters = s[..g[i].0].chars().rev().take_while(|c| c.is_alphabetic()).count();
        let oh = letters == 1 && matches!(s.as_bytes()[g[i].0 - 1], b'O' | b'o');
        let attached = matches!(letters, 1 | 2) && !oh && !(s.as_bytes()[g[i].0] == b'0' && g[i].1 - g[i].0 >= 4);
        // The 0 in 4.0 starts nothing.
        let b = s.as_bytes();
        let decimal = g[i].0 >= 2
            && b[g[i].0 - 1] == b'.'
            && b[g[i].0 - 2].is_ascii_digit()
            && b[g[i].0] == b'0'
            && (i == 0 || g[i].1 - g[i].0 <= 2);
        // After "Tel." even a short local number counts.
        let label = before.trim_end_matches(['(', ' ', '.', ':', ')', '\n', '\u{a0}', '+']);
        let label = label.rsplit(|c: char| !c.is_alphabetic()).next().unwrap_or("").to_lowercase();
        let told = TELEPHONE.contains(&label.as_str());
        let (mut n, mut sizes, mut found) = (String::from(if oh { "0" } else { "" }), vec![], None);
        for j in i..g.len().min(i + 9) {
            if j > i && !near(g[j - 1].1, g[j].0) {
                break;
            }
            n.push_str(&s[g[j].0..g[j].1]);
            sizes.push(g[j].1 - g[j].0);
            if (told && (5..=15).contains(&n.len())) || (!attached && !decimal && is_phone(&n, &sizes, plus, country)) {
                found = Some(j);
            }
        }
        match found {
            Some(j) => {
                out.push((
                    if plus {
                        before.len() - before.chars().next_back().map_or(0, char::len_utf8)
                    } else {
                        g[i].0 - usize::from(oh)
                    },
                    g[j].1,
                ));
                i = j + 1;
            }
            None => i += 1,
        }
    }
    out
}

/// An email address or a social media page, as one word of some text.
fn is_personal(word: &str) -> bool {
    let email = word.match_indices('@').any(|(i, _)| {
        let host = word[i + 1..].split(|c: char| !c.is_alphanumeric() && !matches!(c, '.' | '-')).next().unwrap_or("");
        let end = host.trim_end_matches('.').rsplit_once('.');
        word[..i].ends_with(|c: char| c.is_alphanumeric() || matches!(c, '_' | '-' | '.'))
            && end.is_some_and(|(a, b)| {
                a.chars().count() >= 2 && b.chars().count() >= 2 && b.chars().all(char::is_alphabetic)
            })
    });
    let low = deunicode::deunicode(word).to_ascii_lowercase();
    let host = low
        .rsplit("://")
        .next()
        .and_then(|r| r.strip_prefix("www.").or(Some(r)))
        .and_then(|r| r.split_once('/'))
        .map_or("", |x| x.0);
    email
        || (low.contains('/') && SOCIAL_NAMES.iter().any(|n| low.contains(n)))
        || SOCIAL
            .iter()
            .any(|d| host.ends_with(d) && (host.len() == d.len() || host.as_bytes()[host.len() - d.len() - 1] == b'.'))
}

/// A mobile number in a web address. Most long numbers there are only a page's number, so this is strict.
fn has_mobile(path: &str, country: Country) -> bool {
    let g = digit_groups(path);
    let mobile = |n: &str| {
        let n = n.strip_prefix("00").unwrap_or(n);
        let (code, starts, sizes): (_, &[&str], _) = match country {
            Country::Nl => ("31", &["6"], 9..=9),
            Country::Gb => ("44", &["7"], 10..=10),
            Country::De => ("49", &["15", "16", "17"], 10..=11),
            Country::Tr => ("90", &["5"], 10..=10),
            Country::Au => ("61", &["4"], 9..=9),
            Country::Ca => return false,
        };
        let rest = n.strip_prefix('0').or_else(|| n.strip_prefix(code));
        rest.is_some_and(|r| sizes.contains(&r.len()) && starts.iter().any(|s| r.starts_with(s)))
    };
    (0..g.len()).any(|i| {
        let mut n = String::new();
        let mut sizes = vec![];
        for j in i..g.len().min(i + 6) {
            if j > i && !(g[j].0 - g[j - 1].1 == 1 && matches!(&path[g[j - 1].1..g[j].0], "-" | "." | "_")) {
                break;
            }
            n.push_str(&path[g[j].0..g[j].1]);
            sizes.push(g[j].1 - g[j].0);
            // Part of a longer code: f0601234567b5.
            if path[g[j].1..].starts_with(|c: char| matches!(c, 'a'..='f')) {
                continue;
            }
            if mobile(&n) || (country == Country::Ca && (sizes == [3, 3, 4] || sizes == [1, 3, 3, 4])) {
                return true;
            }
        }
        false
    })
}

/// A website that can be published, cut back to its home page if the rest has somebody's mobile number in it.
pub fn safe_site(s: &str, country: Country) -> Option<String> {
    let url = public_site(s)?;
    if !has_mobile(&url, country) {
        return Some(url);
    }
    let (scheme, rest) = url.split_once("://")?;
    let host = rest.split('/').next()?;
    (!has_mobile(host, country)).then(|| format!("{scheme}://{host}"))
}

/// Text that can be published as it is. None if there's a phone number, an email address or a social media page anywhere
/// in it: people type them into streets, postcodes and opening hours.
pub fn without_contact(s: Option<&String>, country: Country) -> Option<String> {
    let s = s?;
    // Broken email addresses count too, like jan@t-online de. But Colors@Home is a shop.
    let broken = s.match_indices('@').any(|(i, _)| {
        s[..i].ends_with(|c: char| c.is_alphanumeric() || matches!(c, '_' | '-' | '.'))
            && s[i + 1..].starts_with(char::is_lowercase)
    });
    (!broken && !s.split_whitespace().any(is_personal) && phones_in(s, country).is_empty()).then(|| s.clone())
}

const PHONE_WORDS: &[&str] = &[
    "tel",
    "tele",
    "telefon",
    "telefoon",
    "telephone",
    "phone",
    "ph",
    "gsm",
    "cep",
    "hotline",
    "whatsapp",
    "call",
    "fax",
    "mob",
    "mobile",
    "mobil",
    "handy",
    "email",
    "mail",
    "no",
    "nr",
    "tlf",
    "iletisim",
    "contact",
    "cell",
    "text",
    "bel",
    "or",
    "oder",
    "veya",
];

/// A name without the phone numbers, email addresses and social media pages that were typed into it. None if nothing is left.
pub fn clean_name(s: &str, country: Country) -> Option<String> {
    // "https://www.example.nl/" is called example.nl. A longer link isn't part of a name.
    let plain = s.split_whitespace().filter_map(|w| match w.to_ascii_lowercase().find("://") {
        Some(i) if !is_personal(w) => {
            let rest = w[i + 3..].trim_end_matches('/');
            let rest = if rest.to_ascii_lowercase().starts_with("www.") { &rest[4..] } else { rest };
            (!rest.contains('/')).then_some(rest)
        }
        _ => Some(w),
    });
    let linkless = plain.collect::<Vec<_>>().join(" ");
    let s = if s.contains("://") { linkless.trim_end_matches([' ', '-', ':', ',']) } else { s };
    let phones = phones_in(s, country);
    if phones.is_empty() && !s.split_whitespace().any(is_personal) {
        // Nothing but a long number: whatever it is, it isn't a name.
        let digits = s.bytes().filter(u8::is_ascii_digit).count();
        let years = s.starts_with("18") || s.starts_with("19");
        let number = digits >= 9 && s.bytes().all(|c| c.is_ascii_digit() || (c == b' ' && !years));
        return (!s.is_empty() && !number).then(|| s.to_string());
    }
    let mut parts: Vec<&str> = vec![];
    let mut at = 0;
    for (a, b) in phones {
        parts.push(&s[at..a]);
        at = b;
    }
    parts.push(&s[at..]);
    let edge = |c: char| c.is_whitespace() || "-\u{2013}\u{2014}:,;|/.&+*_(~=\u{2022}".contains(c);
    let mut words: Vec<&str> = vec![];
    let last = parts.len() - 1;
    for (i, part) in parts.iter().enumerate() {
        let here = words.len();
        for w in part.split_whitespace() {
            if is_personal(w) {
                drop_label(&mut words);
            } else if !(i > 0 && words.len() == here && w.chars().all(|c| edge(c) || c == ')')) {
                words.push(w);
            }
        }
        if i < last {
            drop_label(&mut words);
        }
    }
    let name = words.join(" ").replace("()", "").replace("( )", "");
    let name = name.trim_matches(edge);
    let name = if name.contains('(') { name } else { name.trim_matches(|c| edge(c) || c == ')') };
    let name = name.split_whitespace().collect::<Vec<_>>().join(" ");
    (name.chars().filter(|c| c.is_alphabetic()).count() >= 2).then_some(name)
}

/// Drops "Tel:" and loose punctuation from the end, once the number after it has gone.
fn drop_label(words: &mut Vec<&str>) {
    while let Some(w) = words.last() {
        let plain = deunicode::deunicode(w).to_ascii_lowercase();
        let plain = plain.trim_matches(|c: char| !c.is_ascii_alphanumeric());
        if !plain.is_empty() && !PHONE_WORDS.contains(&plain) {
            break;
        }
        words.pop();
    }
}

/// (host, host with path), without the scheme, www, query or trailing slash.
pub fn site_key(s: &str) -> Option<(String, String)> {
    let s = s.trim().to_ascii_lowercase();
    let s = s.split_once("://").map_or(s.as_str(), |(_, rest)| rest);
    let s = s.split(['?', '#']).next()?.trim_end_matches('/');
    let s = s.strip_prefix("www.").unwrap_or(s);
    let host = s.split('/').next()?;
    (host.contains('.') && !host.contains(' ')).then(|| (host.to_string(), s.to_string()))
}

pub fn postcode_key(s: &str) -> Option<String> {
    let k: String = s.chars().filter(|c| c.is_ascii_alphanumeric()).collect::<String>().to_ascii_uppercase();
    (k.len() >= 3).then_some(k)
}

/// The house number in "Dorpsstraat 12a" or "12a High Street": its digits, without the suffix.
pub fn house_key(s: &str) -> Option<u32> {
    let words: Vec<&str> = s.split(|c: char| !c.is_ascii_alphanumeric()).filter(|w| !w.is_empty()).collect();
    let number = |w: &&str| {
        let d: String = w.chars().take_while(char::is_ascii_digit).collect();
        (w.len() - d.len() <= 1).then(|| d.parse().ok()).flatten()
    };
    words.iter().skip(1).find_map(number).or_else(|| words.first().and_then(number))
}

/// How rare each word is, so that sharing "Vermeer" counts for more than sharing "restaurant".
pub struct Rarity {
    weight: HashMap<String, f64>,
    unseen: f64,
}

impl Rarity {
    pub fn new<'a>(names: impl Iterator<Item = &'a Vec<String>>) -> Self {
        let (mut count, mut total) = (HashMap::<String, u32>::new(), 0u32);
        for t in names {
            total += 1;
            let mut seen: Vec<&String> = t.iter().collect();
            seen.sort();
            seen.dedup();
            for w in seen {
                *count.entry(w.clone()).or_default() += 1;
            }
        }
        let n = f64::from(total.max(1));
        Rarity {
            weight: count.into_iter().map(|(w, c)| (w, (n / f64::from(c)).ln() + 0.1)).collect(),
            unseen: n.ln() + 0.1,
        }
    }

    pub fn of(&self, w: &str) -> f64 {
        *self.weight.get(w).unwrap_or(&self.unseen)
    }
}

#[derive(Clone, Copy, Debug, Default)]
pub struct NameMatch {
    /// 0 to 1: how alike the whole names are.
    pub alike: f64,
    /// 0 to 1: how much of the shorter name is inside the longer one, rare words counting more.
    pub inside: f64,
    /// Total rarity of the words they share.
    pub shared: f64,
}

pub fn compare_names(a: &[String], b: &[String], rarity: &Rarity) -> NameMatch {
    if a.is_empty() || b.is_empty() {
        return NameMatch::default();
    }
    let spelled = strsim::normalized_levenshtein(&a.concat(), &b.concat());
    let sum = |t: &[String]| t.iter().map(|w| rarity.of(w)).sum::<f64>();
    let (wa, wb) = (sum(a), sum(b));
    let mut used = vec![false; b.len()];
    let mut shared = 0.0;
    for w in a {
        let hit = (0..b.len()).filter(|&j| !used[j]).find(|&j| {
            b[j] == *w || (w.len() >= 5 && b[j].len() >= 5 && strsim::normalized_levenshtein(w, &b[j]) >= 0.8)
        });
        if let Some(j) = hit {
            used[j] = true;
            shared += rarity.of(w).min(rarity.of(&b[j]));
        }
    }
    NameMatch {
        alike: spelled.max((2.0 * shared / (wa + wb)).min(1.0)),
        inside: (shared / wa.min(wb)).min(1.0),
        shared,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blanks_are_missing() {
        for s in ["", "  ", "nan", "NaN", "None", "null"] {
            assert_eq!(present(Some(s)), None, "{s:?}");
        }
        assert_eq!(present(Some(" Nando's ")), Some("Nando's".into()));
        assert_eq!(present(None), None);
        let site = |s: &str| vec![s.to_string()];
        assert_eq!(name_from_site("NAN", &site("http://www.nan.example/")), Some("NAN".into()));
        assert_eq!(name_from_site("unknown", &site("http://www.shop.example/")), None);
        assert_eq!(name_from_site("-", &site("http://www.zoek.example/")), None);
        assert_eq!(name_from_site("nan", &[]), None);
    }

    #[test]
    fn names() {
        assert_eq!(tokens("Café 't Hoekje B.V."), ["cafe", "t", "hoekje"]);
        assert_eq!(tokens("De"), ["de"]);
        assert_eq!(tokens("Müller & Söhne GmbH"), ["muller", "sohne"]);
        assert!(!tokens("東京").is_empty());
    }

    #[test]
    fn phones() {
        let k = phone_key("+31 20 123 4567");
        assert!(k.is_some());
        assert_eq!(k, phone_key("020-1234567"));
        assert_eq!(k, phone_key("0031201234567"));
        assert_eq!(k, phone_key("+31 (0)20 1234567"));
        assert_eq!(phone_key("112"), None);
        assert_eq!(phone_key("000000000"), None);
    }

    #[test]
    fn no_personal_numbers() {
        use Country::{Au, Ca, De, Gb, Nl, Tr};
        for (c, mobile) in [
            (Nl, "06 12345678"),
            (Nl, "+31 6 12345678"),
            (Nl, "31612345678"),
            (Nl, "+31 (0)6 12345678"),
            (Gb, "07400 123456"),
            (Gb, "070 1234 5678"),
            (Gb, "+44 (0)7400 123456"),
            (De, "0151 23456789"),
            (De, "+49 171 2345678"),
            (De, "4915123456789"),
            (Tr, "0532 123 45 67"),
            (Tr, "905321234567"),
            (Au, "0412 345 678"),
            (Au, "61412345678"),
            (Nl, "+44 7400 123456"),
            (Nl, "1234"),
            (Nl, ""),
            (Ca, "+1 416-555-0123"),
            (Ca, "416 555 0123"),
            (Nl, "+34 612 345 678"),
            (Nl, "call Jan 0201234567"),
        ] {
            assert_eq!(public_phone(mobile, c), None, "{mobile}");
        }
        for (c, number, want) in [
            (Nl, "020 123 4567", "+31201234567"),
            (Nl, "+31 (0)20 123 4567", "+31201234567"),
            (Nl, "31201234567", "+31201234567"),
            (Nl, "0031 20 1234567", "+31201234567"),
            (Gb, "020 7946 0018", "+442079460018"),
            (De, "030 123456", "+4930123456"),
            (Tr, "0212 123 45 67", "+902121234567"),
            (Au, "(02) 5550 1234", "+61255501234"),
            (Ca, "1-800-555-0199", "+18005550199"),
            (Nl, "+49 30 123456", "+4930123456"),
        ] {
            assert_eq!(public_phone(number, c).as_deref(), Some(want), "{number}");
        }
    }

    /// Google's phone number data is the referee: of many made-up numbers, none we'd publish may be personal.
    #[test]
    fn a_second_opinion_on_personal_numbers() {
        use phonenumber::{Type, metadata::DATABASE};
        let (mut seed, mut published) = (7u64, 0);
        for (country, name, code) in Country::ALL {
            let id = name.parse().unwrap();
            for i in 0..1500u64 {
                seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                let len = if country == Country::De { 7 + i % 5 } else { 9 + i % 2 };
                // Every three-digit start gets its turn.
                let n = format!("{:03}{:08}", i % 1000, (seed >> 20) % 100_000_000);
                let Some(out) = public_phone(&format!("+{code}{}", &n[..len as usize]), country) else {
                    continue;
                };
                published += 1;
                if let Ok(p) = phonenumber::parse(Some(id), &out) {
                    let t = p.number_type(&DATABASE);
                    assert!(!matches!(t, Type::Mobile | Type::PersonalNumber | Type::Pager), "{out} is {t:?}");
                }
            }
        }
        assert!(published > 1000, "{published}");
    }

    #[test]
    fn no_contact_details_in_text() {
        use Country::{Au, Ca, De, Gb, Nl, Tr};
        for (c, s, want) in [
            (Gb, "Harbour Taxis 01632 960123", Some("Harbour Taxis")),
            (Ca, "Sam - The Example Broker 416.555.0134", Some("Sam - The Example Broker")),
            (Ca, "Hotline: 6475550110", None),
            (Ca, "Serrurier Exemple #1 514 555-0197 24/7", Some("Serrurier Exemple 24/7")),
            (Ca, "Towing 1 250 555 0157", Some("Towing")),
            (Ca, "1000012345 Ontario Inc", Some("1000012345 Ontario Inc")),
            (Au, "ABCD Tel: 08 5550 1234", Some("ABCD")),
            (Au, "Sample Motor Inn (08) 5550 0123", Some("Sample Motor Inn")),
            (Au, "Lions. 0491 570 156 or 0491 570 157", Some("Lions")),
            (Au, "Games (ACN 987 654 321).", Some("Games (ACN 987 654 321).")),
            (Tr, "Nakliye Ornek. 05321234567", Some("Nakliye Ornek")),
            (Tr, "Oto 532-1234567", Some("Oto")),
            (Tr, "Spot 0532 123 45 67 Ornek", Some("Spot Ornek")),
            (Nl, "Massage Voorbeeld 06-12345678", Some("Massage Voorbeeld")),
            (De, "Taxi Muster 0781 12345", Some("Taxi Muster")),
            (De, "12.4.1945 4.5.1945", Some("12.4.1945 4.5.1945")),
            (De, "Denkmal 1914-18 1939-45", Some("Denkmal 1914-18 1939-45")),
            (De, "Linie 421/422/451", Some("Linie 421/422/451")),
            (Nl, "Voorbeeld@example.com", None),
            (Nl, "34612345678", None),
            (Ca, "Auto 4.0 (1234-5678 Quebec Inc.)", Some("Auto 4.0 (1234-5678 Quebec Inc.)")),
            (Au, "12 345 678 901", None),
            (Nl, "Caf\u{e9} (bar) @ Work", Some("Caf\u{e9} (bar) @ Work")),
            (De, "FeWo am Teich, fewo@example.de", Some("FeWo am Teich")),
            (Gb, "Jo +44 77 009 001 23", Some("Jo")),
            (Nl, "Bar https://wa.me/31612345678", Some("Bar")),
            (Nl, "https://www.a-b.nl/", Some("a-b.nl")),
            (Nl, "RK Kerk Https://goo.gl/maps/1ab2c", Some("RK Kerk")),
            (Nl, "Object (code M0.45.1048.1/1982)", Some("Object (code M0.45.1048.1/1982)")),
            (Nl, "https://www.Dierenkliniek Voorbeeld", Some("Dierenkliniek Voorbeeld")),
            (Tr, "Ak Ornek-O5321234567", Some("Ak Ornek")),
            (Tr, "Bicakwhatsapp5321234567", Some("Bicakwhatsapp")),
            (Tr, "Cafe Antalya 532 123 4 567", Some("Cafe Antalya")),
            (Tr, "https://www.instagram.com/x/", None),
            (Nl, "Caf\u{e9} 1940-1945", Some("Caf\u{e9} 1940-1945")),
        ] {
            assert_eq!(clean_name(s, c).as_deref(), want, "{s}");
        }
        for (c, s, want) in [
            (Tr, "https://a.net/hurda-05321234567", Some("https://a.net")),
            (Tr, "https://wsend.co/905321234567", None),
            (Tr, "http://m.me/05321234567AYDIN", None),
            (Tr, "http://a.tr/05321234567AYDIN", Some("http://a.tr")),
            (Gb, "http://07400123456.co.uk/a", None),
            (Ca, "https://b.ca/call-416-555-0123", Some("https://b.ca")),
            (Gb, "https://esso.co.uk/x-100123456", Some("https://esso.co.uk/x-100123456")),
            (Nl, "https://a.nl/24/7-0c4c3f0601234567b5ca", Some("https://a.nl/24/7-0c4c3f0601234567b5ca")),
            (Nl, "https://a.nl/2013-06-26-15-26-49/b", Some("https://a.nl/2013-06-26-15-26-49/b")),
            (De, "https://www.vbb.de/900123456", Some("https://www.vbb.de/900123456")),
        ] {
            assert_eq!(safe_site(s, c).as_deref(), want, "{s}");
        }
        for (c, s) in [
            (Gb, "AB12 3CD ( jo@example.com)"),
            (De, "nach Vereinbarung. Tel 0721-123456 oder 0171-2345678"),
            (De, "+49 (0)36603 123456"),
            (De, "Anfrage unter 05502 123"),
            (De, "Termine Tel. 12 34 56"),
            (De, "Beratung unter 0361-123456789"),
            (De, "Tel Max.muster@t-online de"),
            (Tr, "0532 123 45 67"),
            (Tr, "5321234567"),
            (Ca, "Please Call me 289 555 0127"),
            (Gb, "https://www.facebook.com/groups/123456789012345/"),
        ] {
            assert_eq!(without_contact(Some(&s.to_string()), c), None, "{s}");
        }
        for (c, s) in [
            (Gb, "Mo-Fr 08:00-18:00; Sa 09:00-12:00"),
            (De, "Mo-Fr 08:00-12:00,13:00-18:00; PH off"),
            (Nl, "Plein 1940-1945 53"),
            (Ca, "#123 12345 67 Ave"),
            (Ca, "123-4567 890th Street"),
            (Au, "12341-12349 Sample Highway"),
            (Nl, "1234 AB"),
            (Nl, "Colors@Home"),
            (Au, "Shop G012/123-129 Sample St"),
            (Au, "Shop L01 234 567-569 Sample Highway"),
            (Nl, "zie https://www.pathe.nl/bioscoop"),
            (De, "2026 Apr 01-2026 Oct 31: Mo-Su 10:00-18:00"),
            (De, "Q132497073"),
            (De, "Mobile Pflege 2024"),
            (Au, "ABN 12 345 678 901"),
        ] {
            assert!(without_contact(Some(&s.to_string()), c).is_some(), "{s}");
        }
    }

    #[test]
    fn no_personal_links() {
        for s in [
            "jan@example.nl",
            "mailto:jan@example.nl",
            "https://www.facebook.com/jan",
            "nl-nl.facebook.com/x",
            "https://instagram.com/x",
            "https://wa.me/31612345678",
            "not a site",
            "http://M.facebook.com.tr/x",
            "https://a.com/https://www.facebook.com/profile.php",
            "http://facebook.comx/",
            "https://www.wa.me/31612345678",
            "wa.me0612345678",
            "https://lynk.id/wa.me/1",
            "https://wa.me0612345678/",
            "http://fb.com.tr/x",
            "https://İnstagram.com/x",
        ] {
            assert_eq!(public_site(s), None, "{s}");
        }
        assert_eq!(public_site("http://example.nl/a?utm_source=x#top"), Some("http://example.nl/a".into()));
        assert_eq!(public_site("http://www.samplefb.com/"), Some("http://www.samplefb.com/".into()));
        assert_eq!(public_site("http://www.samplewa.me"), Some("http://www.samplewa.me".into()));
        assert_eq!(public_site("https://fb.sample.com.au/a"), Some("https://fb.sample.com.au/a".into()));
        assert_eq!(public_site("example.nl/"), Some("https://example.nl/".into()));
    }

    #[test]
    fn sites() {
        let a = site_key("https://www.Example.nl/shop/?utm_source=x").unwrap();
        assert_eq!(a, ("example.nl".into(), "example.nl/shop".into()));
        assert_eq!(site_key("geen"), None);
    }

    #[test]
    fn houses() {
        assert_eq!(house_key("VOORBEELDLAAN 301"), Some(301));
        assert_eq!(house_key("12a High Street"), Some(12));
        assert_eq!(house_key("Plein 1944 7"), Some(1944)); // known limit: it only costs a match
        assert_eq!(house_key("Kerkplein"), None);
    }

    #[test]
    fn rare_words_count_more() {
        let names: Vec<Vec<String>> = (0..1000).map(|i| vec!["restaurant".into(), format!("name{i}x")]).collect();
        let r = Rarity::new(names.iter());
        let t = |s: &str| tokens(s);
        let same = compare_names(&t("Restaurant Vermeer"), &t("Vermeer"), &r);
        let diff = compare_names(&t("Restaurant Vermeer"), &t("Restaurant Hals"), &r);
        assert!(same.inside > 0.99 && same.shared > 5.0, "{same:?}");
        assert!(diff.alike < 0.75 && diff.shared < 1.0, "{diff:?}");
    }
}
