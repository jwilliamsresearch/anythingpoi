use crate::kinds::KindId;
use crate::text;

/// One record from one source. Text fields are None when the source has nothing there.
#[derive(Clone, Debug, Default)]
pub struct Place {
    /// "node/123" for OpenStreetMap, the GERS id for Overture.
    pub id: String,
    pub lon: f64,
    pub lat: f64,
    pub name: String,
    pub other_names: Vec<String>,
    pub kind: KindId,
    /// The source's own category: "amenity=cafe", or Overture's most specific category.
    pub raw_category: Option<String>,
    pub phones: Vec<String>,
    pub websites: Vec<String>,
    pub street: Option<String>,
    pub house_number: Option<String>,
    pub postcode: Option<String>,
    pub city: Option<String>,
    pub wikidata: Option<String>,
    pub brand: Option<String>,
    pub operator: Option<String>,
    pub opening_hours: Option<String>,
    pub cuisine: Option<String>,
    pub wheelchair: Option<String>,
    /// Overture only.
    pub confidence: Option<f64>,
    pub status: Option<String>,
    pub datasets: Vec<String>,
}

/// The comparable form of a place.
pub struct Keys {
    pub names: Vec<Vec<String>>,
    pub phones: Vec<u64>,
    pub sites: Vec<(String, String)>,
    pub address: Option<(String, u32)>,
}

impl Keys {
    pub fn new(p: &Place) -> Self {
        let mut names = vec![text::tokens(&p.name)];
        for n in &p.other_names {
            let t = text::tokens(n);
            if !names.contains(&t) {
                names.push(t);
            }
        }
        // OpenStreetMap has the number in its own field. Overture has one line, "Dorpsstraat 12".
        let house = p.house_number.as_deref().or(p.street.as_deref()).and_then(text::house_key);
        Keys {
            names,
            phones: p.phones.iter().filter_map(|s| text::phone_key(s)).collect(),
            sites: p.websites.iter().filter_map(|s| text::site_key(s)).collect(),
            address: p.postcode.as_deref().and_then(text::postcode_key).zip(house),
        }
    }
}
