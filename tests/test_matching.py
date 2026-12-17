from bot import matching

AAR = {"symbol": "AIR", "name": "AAR Corp. Common Stock", "class": "us_equity"}
ROPER = {"symbol": "ROP", "name": "Roper Technologies, Inc. Common Stock", "class": "us_equity"}


def mentions(symbol, name, text, cls="us_equity"):
    return matching.mentions_company(symbol, {"symbol": symbol, "name": name, "class": cls}, text)


def test_airbus_news_is_not_aar():
    text = "Airbus Wins German Armed Forces Contract for Missile Detection Satellites"
    assert not matching.mentions_company("AIR", AAR, text)
    # "Air" con minúsculas tampoco cuenta como el símbolo AIR.
    assert not matching.mentions_company("AIR", AAR, "Airbus wins U.S. Air Force deal")


def test_roche_news_is_not_roper():
    assert not matching.mentions_company(
        "ROP", ROPER, "Roche Reports Positive Phase III CELESTIMO Study Results for Lunsumio")
    assert not matching.mentions_company(
        "ROP", ROPER, "FDA Approves Roche's Gazyva for Systemic Lupus Erythematosus")


def test_real_news_about_the_company_passes():
    assert matching.mentions_company("AIR", AAR, "AAR Corp. Reports Second Quarter Results")
    assert matching.mentions_company("AIR", AAR, "Contract awarded (NYSE: AIR) for landing gear")
    assert matching.mentions_company("ROP", ROPER, "Roper Technologies Raises Guidance")


def test_common_name_forms():
    assert mentions("LLY", "Eli Lilly and Company Common Stock", "FDA Approves Lilly's Foundayo")
    assert mentions("AMD", "Advanced Micro Devices, Inc. Common Stock", "Fei-Fei Li Appointed at AMD")
    assert mentions("JNJ", "Johnson & Johnson Common Stock", "Johnson & Johnson Unit Gets FDA Approval")
    assert mentions("GD", "General Dynamics Corporation Common Stock", "General Dynamics Awarded $5.35 Billion")
    assert mentions("NVO", "Novo Nordisk A/S Common Stock", "Novo Nordisk Receives FDA Approval")
    assert mentions("BABA", "Alibaba Group Holding Limited American Depositary Shares each representing "
                    "eight Ordinary share", "Alibaba's Qwen Model Integrated into Apple Intelligence")
    assert mentions("GRAL", "GRAIL, Inc. Common Stock", "FDA Approves GRAIL's Galleri")
    assert mentions("BMY", "Bristol-Myers Squibb Company Common Stock", "Bristol Myers Squibb to Acquire Halia")
    assert mentions("BTCUSD", "Bitcoin  / US Dollar", "BTC hack drains exchange", cls="crypto")


def test_summary_counts():
    text = "Defense stocks rally on new orders\nAAR Corp said it won a $200 million contract."
    assert matching.mentions_company("AIR", AAR, text)


def test_other_mislabeled_feed_news():
    assert not mentions("PEP", "PepsiCo, Inc. Common Stock", "Polenergia Subsidiary Wins Court Case")
    assert not mentions("OR", "OR Royalties Inc. Common Shares", "Goldman Sachs raises L'Oréal price target")
    assert not mentions("SAFE", "Safehold Inc. Common Stock", "Safe at Sea Receives Additional Order from NATO")
    assert not mentions("EVO", "Evotec SE American Depositary Shares", "Evolution AB (publ) Reports Share Repurchases")
    assert not mentions("AI", "C3.ai, Inc. Class A Common Stock", "Nvidia unveils new AI chips")


def test_company_name_drops_share_class():
    assert matching.company_name(AAR) == "AAR Corp"
    assert matching.company_name({"name": "OR Royalties Inc. Common Shares"}) == "OR Royalties Inc"
    assert matching.company_name(None) == ""


def test_no_name_and_no_ticker_is_rejected():
    assert not matching.mentions_company("XYZ", None, "Some other company wins contract")
    assert not matching.mentions_company("AIR", AAR, "")
