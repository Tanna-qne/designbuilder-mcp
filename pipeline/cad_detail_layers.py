"""Explicit drawing detail layers, applied before wall or room recognition."""

FURNITURE_DETAIL = (
    r"(?:^|[-_ #.])(?:STUHL|ST(?:Ü|UE)HLE(?:MINT(?:LOUNGE)?)?|"
    r"(?:ROLL)?TISCH(?:E|TENNISPLATTE)?|EINRICHTUNG|M(?:Ö|OE)BEL|"
    r"MOBILI[AÁ]RIO|CHAIRS?|TABLES?|FURNITURE)(?:$|[-_ #.])"
)
DIMENSION_DETAIL = (
    r"(?:^|[-_ #.])(?:BEMA(?:SS|ß)UNG(?:EN)?|MA(?:SS|ß)KETTE[N]?|"
    r"ZUSATZBEMA(?:SS|ß)UNG|COTAS)(?:$|[-_ #.])|寸法"
)