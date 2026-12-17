//! Response framing for loopback JSON APIs only. Bound every read, including trailers.
use std::io::{self, BufRead, Read};
const MAX_HEADER: u64 = 64 * 1024;
const MAX_BODY: usize = 1024 * 1024;

pub(super) struct Reply {
    pub code: u16,
    pub persistent: bool,
    pub body: Vec<u8>,
    pub evidence: Vec<(String, String)>,
}

fn malformed() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "Invalid sibling response")
}

fn line(reader: &mut impl BufRead, into: &mut Vec<u8>, budget: &mut u64) -> io::Result<usize> {
    let n = reader.take(*budget).read_until(b'\n', into)?;
    if n == 0 {
        return Err(io::ErrorKind::UnexpectedEof.into());
    }
    if n < 2 || !into.ends_with(b"\r\n") {
        return Err(malformed());
    }
    *budget -= u64::try_from(n).map_err(|_| malformed())?;
    Ok(n)
}

fn chunks(reader: &mut impl BufRead) -> io::Result<Vec<u8>> {
    let mut body = Vec::new();
    let mut tmp = Vec::new();
    let mut budget = MAX_HEADER;
    loop {
        tmp.clear();
        line(reader, &mut tmp, &mut budget)?;
        let httparse::Status::Complete((_, size)) =
            httparse::parse_chunk_size(&tmp).map_err(|_| malformed())?
        else {
            return Err(malformed());
        };
        if size == 0 {
            while line(reader, &mut tmp, &mut budget)? != 2 {}
            return Ok(body);
        }
        let offset = body.len();
        let len = usize::try_from(size).map_err(|_| malformed())?;
        if len > MAX_BODY - offset {
            return Err(malformed());
        }
        body.resize(offset + len, 0);
        reader.read_exact(&mut body[offset..])?;
        if line(reader, &mut tmp, &mut budget)? != 2 {
            return Err(malformed());
        }
    }
}

pub(super) fn receive(reader: &mut impl BufRead) -> io::Result<Reply> {
    let mut data = Vec::with_capacity(512);
    let mut budget = MAX_HEADER;
    while line(reader, &mut data, &mut budget)? != 2 {}
    let mut fields = [httparse::EMPTY_HEADER; 100];
    let mut response = httparse::Response::new(&mut fields);
    if !response
        .parse(&data)
        .map_err(|_| malformed())?
        .is_complete()
    {
        return Err(malformed());
    }
    let code = response.code.ok_or_else(malformed)?;
    let mut persistent = response.version == Some(1) && code < 400;
    let mut json = false;
    let mut chunked = false;
    let mut length = None;
    let mut evidence = Vec::new();
    for field in response.headers.iter() {
        let name = field.name;
        if name.eq_ignore_ascii_case("Content-Length") {
            if length.is_some() || !field.value.iter().all(u8::is_ascii_digit) {
                return Err(malformed());
            }
            let value = std::str::from_utf8(field.value).map_err(|_| malformed())?;
            length = Some(value.parse::<usize>().map_err(|_| malformed())?);
        } else if name.eq_ignore_ascii_case("Content-Type") {
            if json
                || !field
                    .value
                    .split(|b| *b == b';')
                    .next()
                    .is_some_and(|s| s.trim_ascii().eq_ignore_ascii_case(b"application/json"))
            {
                return Err(malformed());
            }
            json = true;
        } else if name.eq_ignore_ascii_case("Transfer-Encoding") {
            if chunked || !field.value.eq_ignore_ascii_case(b"chunked") {
                return Err(malformed());
            }
            chunked = true;
        } else if name.eq_ignore_ascii_case("Connection")
            && !field.value.eq_ignore_ascii_case(b"keep-alive")
        {
            persistent = false;
        } else if name.starts_with("X-") || name.starts_with("x-") {
            // Keep duplicates: an ambiguous receipt must not look like a unique pin.
            let value = std::str::from_utf8(field.value).map_err(|_| malformed())?;
            evidence.push((name.to_owned(), value.to_owned()));
        }
    }
    if !json {
        return Err(malformed());
    }
    let body = match (length, chunked) {
        (Some(n), false) if n <= MAX_BODY => {
            let mut buf = vec![0; n];
            reader.read_exact(&mut buf)?;
            buf
        }
        (None, true) => chunks(reader)?,
        (None, false) => {
            persistent = false;
            let mut buf = Vec::new();
            reader.take(1_048_577).read_to_end(&mut buf)?;
            if buf.len() > MAX_BODY {
                return Err(malformed());
            }
            buf
        }
        _ => return Err(malformed()),
    };
    Ok(Reply {
        code,
        persistent,
        body,
        evidence,
    })
}
