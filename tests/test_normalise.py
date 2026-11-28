import pytest

from sponsorlens.normalise import normalise_name, normalise_town, split_trading_name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # suffixes
        ("Tesco Stores Limited", "tesco stores"),
        ("Tesco Stores Ltd", "tesco stores"),
        ("Tesco Stores Ltd.", "tesco stores"),
        ("TESCO STORES LTD", "tesco stores"),
        ("Deloitte LLP", "deloitte"),
        ("J Sainsbury Plc", "j sainsbury"),
        ("Acme Limited Liability Partnership", "acme"),
        ("Acme Public Limited Company", "acme"),
        ("Acme Community Interest Company", "acme"),
        ("Acme CIC", "acme"),
        # (UK) variants, including the glued form seen in the register
        ("F-Secure (UK) Limited", "f secure"),
        ("26 DEGREES GLOBAL MARKETS (UK)LIMITED", "26 degrees global markets"),
        ("Google UK Ltd", "google"),
        ("Google U.K. Ltd", "google"),
        ("THE BIDVEST GROUP (UK) PLC", "bidvest group"),
        # UK in the middle is meaningful and kept
        ("Amazon UK Services Ltd", "amazon uk services"),
        # & / and, punctuation, quotes, brackets
        (
            "Tescon Business & Process Consultancy Limited",
            "tescon business and process consultancy",
        ),
        ("Tescon Business and Process Consultancy Ltd", "tescon business and process consultancy"),
        ('"K" Line Energy Shipping (UK) Limited', "k line energy shipping"),
        ("O S & Ali Services(London) Limited", "o s and ali services london"),
        ("O'Neill's Bar Ltd", "oneills bar"),
        ("  Asian   African Foods Ltd ", "asian african foods"),
        # accents
        ("Café Nero Ltd", "cafe nero"),
        # leading "the"
        ("The Sage Group plc", "sage group"),
        # never strip to empty
        ("Limited", "limited"),
        ("The UK Ltd", "uk"),
        ("", ""),
    ],
)
def test_normalise_name(raw, expected):
    assert normalise_name(raw) == expected


def test_normalise_name_is_idempotent():
    once = normalise_name("THE BIDVEST GROUP (UK) PLC")
    assert normalise_name(once) == once


@pytest.mark.parametrize(
    ("raw", "legal", "trading"),
    [
        (
            "CASA BAMBOO LTD T/a Pho Le Vietnamese Restaurant",
            "CASA BAMBOO LTD",
            "Pho Le Vietnamese Restaurant",
        ),
        (
            "HH KITCHENS LTD Trading as Caprinos Pizza Heywood",
            "HH KITCHENS LTD",
            "Caprinos Pizza Heywood",
        ),
        (
            " Hilton Pharmacy Ltd T/A Hilton Pharmacy & Opticians ",
            "Hilton Pharmacy Ltd",
            "Hilton Pharmacy & Opticians",
        ),
        ("Acme Ltd t/a  Widgets", "Acme Ltd", "Widgets"),
        ("Acme Ltd T.A. Widgets", "Acme Ltd", "Widgets"),
        ("Tesco Stores Limited", "Tesco Stores Limited", None),
        # "ta" inside a word is not a separator
        ("Vista Data Ltd", "Vista Data Ltd", None),
        # a separator with nothing after it is not a split
        ("Acme Ltd T/A", "Acme Ltd T/A", None),
    ],
)
def test_split_trading_name(raw, legal, trading):
    assert split_trading_name(raw) == (legal, trading)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" London  ", "london"),
        ("LONDON", "london"),
        ("Stoke-on-Trent", "stoke on trent"),
        ("Stoke on Trent", "stoke on trent"),
        (" Shoreham-By-Sea", "shoreham by sea"),
        ("Leicester, Leicestershire", "leicester leicestershire"),
        ("St. Albans", "st albans"),
        ("", ""),
    ],
)
def test_normalise_town(raw, expected):
    assert normalise_town(raw) == expected
