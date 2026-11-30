//! iOS 27 device-initiated pairing: we are the "Mac" the iPhone pairs with.

#[cfg(test)]
mod fake_iphone;
pub mod flow;
pub mod host;
pub mod opack;
pub mod record;
pub mod tlv8;
