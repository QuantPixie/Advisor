"""A fund is rated on what it files with the SEC: what it holds and how it is built, never on its name
or on how quiet its price has lately been."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from test_service import engine as engine

from advisor.analytics import fundamentals as F
from advisor.analytics import funds
from advisor.sources import Http, SourceError
from advisor.sources.sec import Sec

ORDER = "ABCDE"
NET = 1_000_000_000.0


def row(pct: float, category: str = "EC", issuer: str = "CORP", extra: str = "", balance: float = 1.0) -> str:
    return (
        f"<invstOrSec><name>x</name><balance>{balance}</balance><pctVal>{pct}</pctVal>"
        f"<assetCat>{category}</assetCat><issuerCat>{issuer}</issuerCat>{extra}</invstOrSec>"
    )


def bond(pct: float, matures: str, issuer: str = "UST", category: str = "DBT") -> str:
    return row(pct, category, issuer, f"<debtSec><maturityDt>{matures}</maturityDt></debtSec>")


def swap(times: float, *, balance: float = 1.0, category: str = "DE") -> str:
    """A total return swap of so many times the fund's net assets."""
    terms = f"<swapDeriv derivCat='SWP'><notionalAmt>{times * NET}</notionalAmt></swapDeriv>"
    # As the filers write them: the category of what it is on, and the issuer as a description.
    return (
        f"<invstOrSec><balance>{balance}</balance><pctVal>0.5</pctVal><assetCat>{category}</assetCat>"
        f"<issuerConditional desc='Total Return Swap' issuerCat='OTHER'/>"
        f"<derivativeInfo>{terms}</derivativeInfo></invstOrSec>"
    )


def future(times: float, category: str = "DCO") -> str:
    terms = f"<payOffProf>Long</payOffProf><notionalAmt>{times * NET}</notionalAmt>"
    contract = f"<derivativeInfo><futrDeriv derivCat='FUT'>{terms}</futrDeriv></derivativeInfo>"
    return row(0.2, category, "OTHER", contract)


def call(pct: float, written: bool = True) -> str:
    side = "Written" if written else "Purchased"
    option = "optionSwaptionWarrantDeriv"
    terms = f"<{option} derivCat='OPT'><writtenOrPur>{side}</writtenOrPur></{option}>"
    return row(pct, "DIR", "OTHER", f"<derivativeInfo>{terms}</derivativeInfo>", balance=-1.0)


def filed(
    name: str, *rows: str, series: str = "S000000001", net: float = NET, borrowed: float = 0.0
) -> bytes:
    """A portfolio report as EDGAR serves it: the namespace and the nesting of a Form N-PORT."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<edgarSubmission xmlns="http://www.sec.gov/edgar/nport"><headerData><seriesClassInfo>'
        "<seriesId>S999999999</seriesId></seriesClassInfo></headerData><formData><genInfo>"
        f"<regName>Example Trust</regName><seriesName>{name}</seriesName><seriesId>{series}</seriesId>"
        "<repPdDate>2026-09-30</repPdDate></genInfo>"
        f"<fundInfo><netAssets>{net}</netAssets><amtPayOneYrBanksBorr>{borrowed}</amtPayOneYrBanksBorr>"
        f"</fundInfo><invstOrSecs>{''.join(rows)}</invstOrSecs></formData></edgarSubmission>"
    ).encode()


def read(name: str, *rows: str, **more: Any) -> dict[str, Any]:
    report = funds.portfolio(filed(name, *rows, **more))
    assert report is not None
    return report


BROAD = [row(0.33)] * 300  # an index of three hundred companies, none of them a hundredth of it
THEME = [row(5.0)] * 8 + [row(1.5)] * 40  # forty-eight companies of one theme
BILLS = [bond(20.0, "2026-11-15")] * 5


def prices(volatility: float, deepest: float, **more: Any) -> dict[str, Any]:
    return {
        "history_sessions": 1200,
        "volatility": {"hv_long_pct": volatility, "hv60_pct": volatility},
        "drawdown": {"max_pct": deepest, "max_1y_pct": deepest},
        "liquidity": {"dollar_volume_20d": 5e8},
        **more,
    }


CALM, ROUGH = prices(17.0, -25.0), prices(35.0, -42.0)


def grade(report: dict[str, Any] | None = None, market: dict[str, Any] | None = CALM, **product: Any) -> str:
    return funds.holdability({"report": report, **product}, market)["grade"]


def test_a_portfolio_report_says_what_a_fund_holds():
    broad = read("Example 300 Index ETF", *BROAD)
    assert (broad["equity_count"], broad["top10_pct"], broad["series"]) == (300, 3.3, "S000000001")
    assert broad["net_assets"] == NET and broad["as_of"] == "2026-09-30"
    assert funds.build(broad) == "plain"

    # A unit investment trust is a series of nothing: it goes by the name it is registered under.
    old = read("N/A", *BROAD, series="")
    assert (old["name"], old["series"]) == ("Example Trust", "")

    # A mortgage pool is repaid long before the date it states: it is debt, and no part of the average.
    mixed = read(
        "Aggregate Bond ETF", *[bond(7.0, "2034-09-30")] * 10, bond(30.0, "2056-09-30", "USGSE", "ABS-MBS")
    )
    assert mixed["debt_pct"] == 100.0 and mixed["maturity_years"] == 8.0 and mixed["government_pct"] == 100.0

    assert funds.portfolio(b"<html>not a report</html>") is None
    assert funds.portfolio(b"<edgarSubmission><unclosed>") is None
    assert funds.portfolio(filed("Wound Up ETF", *BROAD, net=0)) is None


def test_how_a_fund_is_built_is_read_from_what_its_derivatives_carry():
    bills = BILLS[:2]
    tripled = read("Example Growth ETF", *[row(0.38)] * 100, swap(1.4), swap(1.2), *bills)
    assert tripled["derivative_net"] == 2.6 and funds.build(tripled) == "leveraged"

    # A short is signed in the notional by one filer and in the balance by the next.
    for against in (swap(-1.0), swap(1.0, balance=-12085.0)):
        inverse = read("Example Hedge ETF", against, *BILLS)
        assert inverse["derivative_net"] == -1.0 and funds.build(inverse) == "inverse"

    once = read("Example Bitcoin Strategy ETF", future(0.95), *BILLS)
    assert funds.build(once) == "contracts"

    # Options written on what it holds, whatever category the filer put them in; or notes that do the same.
    assert funds.build(read("Example Covered Call ETF", *[row(1.0)] * 100, call(-1.7))) == "overlay"
    assert funds.build(read("Example Premium Income ETF", *[row(0.85)] * 100, row(14.0, "SN"))) == "overlay"
    assert (
        funds.build(read("Example Option Income ETF", *BILLS[:4], call(-11.0), call(7.0, False))) == "options"
    )
    assert funds.build(read("Example Income Fund", *BROAD, borrowed=0.3 * NET)) == "borrowed"

    # Rate and currency contracts hedge a bond fund: they carry nothing.
    hedged = read("Example Core Bond ETF", *[bond(10.0, "2031-09-30")] * 10, swap(3.0, category="DIR"))
    assert hedged["derivative_gross"] == 0 and funds.build(hedged) == "plain"


def test_a_name_decides_nothing_alone_and_neither_does_a_year_of_prices():
    # Words of a leveraged product's name, on funds that hold bonds and nothing else.
    for name in (
        "Example Ultra Short Bond ETF",
        "Example Short-Term Treasury ETF",
        "Example Short Duration ETF",
    ):
        assert funds.build(read(name, *BILLS)) == "plain"
    # A theme fund falls two and three times as far as the market in a sell-off without being its
    # multiple: it holds its stocks, and its report says so.
    wild = ROUGH | {"relative": {"beta_1y": 2.5, "correlation_1y": 0.8}}
    theme = read("Example AI ETF", *THEME)
    assert funds.build(theme, wild) == "plain" and grade(theme, wild) == "B"
    shadow = ROUGH | {"relative": {"beta_1y": 2.9, "correlation_1y": 0.995}}
    assert funds.build(theme, shadow) == "plain"  # what it files outranks how it has moved

    # Where swaps carry the fund and their notional does not add up to its multiple (one filer reports
    # it so), the registered name or the prices settle which it is.
    rows = (swap(0.74), *BILLS)
    assert funds.build(read("Example 2x Long NVDA Daily ETF", *rows)) == "leveraged"
    assert funds.build(read("Example UltraPro Tech", *rows)) == "leveraged"
    assert funds.build(read("Example Bear 1X Shares", *rows)) == "inverse"
    assert funds.build(read("Example Strategy ETF", *rows)) == "contracts"
    assert funds.build(read("Example Strategy ETF", *rows), shadow) == "leveraged"
    mirror = ROUGH | {"relative": {"beta_1y": -1.0, "correlation_1y": -0.99}}
    assert funds.build(read("Example Strategy ETF", *rows), mirror) == "inverse"


def facts(day: str = "2026-09-30", **tags: float) -> dict[str, Any]:
    return {
        "entityName": "Example Trust",
        "facts": {
            "us-gaap": {tag: {"units": {"USD": [{"end": day, "val": value}]}} for tag, value in tags.items()}
        },
    }


def test_a_trust_is_read_from_the_facts_it_reports():
    gold = funds.trust(
        facts(
            AssetsNet=1.4e11,
            InvestmentOwnedPercentOfNetAssets=1.002,
            InvestmentInPhysicalCommoditiesFairValue=1.4e11,
            InvestmentCompanyExpenseRatioAfterIncentiveAllocation=0.004,
        )
    )
    assert gold == {
        "holds": "commodity",
        "as_of": "2026-09-30",
        "net_assets": 1.4e11,
        "expense_ratio_pct": 0.4,
    }
    coins = funds.trust(
        facts(AssetsNet=6e10, InvestmentOwnedPercentOfNetAssets=1.0, CryptoAssetFairValue=6e10)
    )
    assert coins["holds"] == "crypto"
    # One that reports no share of net assets and no name for the thing: what it owns is all it is worth.
    # The number of coins is reported as a number of "contracts", and is none.
    unnamed = funds.trust(
        facts(
            StockholdersEquity=1.53e10,
            InvestmentOwnedAtFairValue=1.53e10,
            InvestmentOwnedBalanceContracts=2e5,
        )
    )
    assert unnamed["holds"] == "asset" and unnamed["net_assets"] == 1.53e10
    pool = funds.trust(facts(PartnersCapital=1.6e9, UnrealizedGainLossOnCommodityContracts=2.8e8))
    assert pool["holds"] == "contracts"

    # Several products under one set of accounts: the facts are all of them, and say nothing of one.
    shared = funds.trust(facts(StockholdersEquity=4e9, UnrealizedGainLossOnDerivatives=1e8), shared=True)
    assert (shared["holds"], shared["net_assets"]) == ("unknown", None)

    # A company under the same industry code: a broker that trades contracts, or anything with a business.
    broker = facts(StockholdersEquity=2e9, UnrealizedGainLossOnDerivatives=1e8, SalariesAndWages=3e8)
    assert funds.trust(broker) is None
    assert funds.trust(facts(StockholdersEquity=2e9, Revenues=5e9, InvestmentOwnedAtFairValue=1e8)) is None
    assert funds.trust({}) is None and funds.trust({"facts": {"ifrs-full": {}}}) is None
    # What it reported years ago is the trust as it was.
    then = facts("2015-09-30", UnrealizedGainLossOnDerivatives=1e8)["facts"]["us-gaap"]
    now = facts(StockholdersEquity=2e9)
    now["facts"]["us-gaap"] |= then
    assert funds.trust(now) is None


def test_a_fund_is_graded_on_what_it_holds_and_how_it_is_built():
    broad = funds.holdability({"report": read("Example 300 Index ETF", *BROAD)}, CALM)
    assert broad["grade"] == "A" and broad["kind"] == "fund" and broad["data_complete"] is True
    assert broad["ceiling"] is None and not broad["warnings"] and "盈利" in broad["basis"]
    assert [(factor["name"], factor["max"]) for factor in broad["factors"]] == list(funds.WEIGHTS.items())
    assert sum(funds.WEIGHTS.values()) == 100

    # One theme, however large the fund: it waits for the theme, and is no index.
    theme = funds.holdability({"report": read("Example AI ETF", *THEME)}, ROUGH)
    assert theme["grade"] == "B" and "行业" in theme["basis"]
    assert grade(read("Example Single Stock Shares", row(92.0), row(8.0, "STIV"))) == "C"

    assert grade(read("Example 0-3 Month Treasury ETF", *BILLS), prices(0.3, -0.1)) == "A"
    long_bonds = funds.holdability(
        {"report": read("Example 20+ Year Treasury ETF", *[bond(10.0, "2052-08-15")] * 10)},
        prices(15.0, -48.0),
    )
    assert long_bonds["grade"] == "B" and long_bonds["ceiling"]["grade"] == "B"
    assert grade(read("Example Covered Call ETF", *[row(0.33)] * 300, call(-1.7))) == "B"

    # Built of contracts: once over it lags what it tracks, and reset daily it need never come back.
    assert grade(read("Example Bitcoin Strategy ETF", future(0.95), *BILLS)) == "C"
    for rows in ((*[row(0.38)] * 100, swap(2.6)), (swap(-1.0), *BILLS)):
        daily = funds.holdability({"report": read("Example Daily ETF", *rows)}, CALM)
        assert daily["grade"] == "E" and daily["score"] <= funds.CEILING["E"] and daily["warnings"]

    # A grade says no more than its score, and the reason for a ceiling is said.
    gold = funds.holdability(
        {"trust": {"holds": "commodity", "as_of": "2026-09-30", "net_assets": 1.4e11}}, CALM
    )
    assert (gold["grade"], gold["score"]) == ("C", funds.CEILING["C"]) and "现金流" in gold["ceiling"][
        "reason"
    ]
    assert gold["product"]["built"] == "direct" and gold["product"]["net_assets"] == 1.4e11
    coins = {"trust": {"holds": "crypto", "as_of": "2026-09-30", "net_assets": 6.7e10}}
    assert funds.holdability(coins, prices(49.0, -62.0))["grade"] == "D"
    assert grade(trust={"holds": "contracts", "as_of": "2026-09-30", "net_assets": 1.6e9}) in "CD"


def test_what_nobody_could_read_never_earns_a_good_grade():
    # Calm prices were all a fund was once rated on. They are a fifth of it now.
    unread = funds.holdability(None, prices(12.0, -10.0))
    assert unread["grade"] == "C" and unread["data_complete"] is False
    assert unread["product"]["built"] == "unknown"
    # And where the prices look like a daily product's, with no report to check them against, worse.
    mirror = CALM | {"relative": {"beta_1y": -1.0, "correlation_1y": -0.97}}
    assert funds.holdability(None, mirror)["grade"] == "D"
    shared = {"trust": {"holds": "unknown", "as_of": "2026-09-30", "net_assets": None}}
    assert (
        grade(trust=shared["trust"]) == "C"
        and grade(trust=shared["trust"], market=prices(110.0, -97.0)) == "E"
    )

    broad = read("Example 300 Index ETF", *BROAD)
    assert grade(broad, None) == "A" and funds.holdability({"report": broad}, None)["data_complete"] is False
    # A fund too small to last, one that has not been through a fall, and one that has been through ruin.
    assert grade(read("Example Tiny ETF", *BROAD, net=2e7)) == "D"
    assert grade(broad, CALM | {"history_sessions": 120}) == "C"
    assert grade(broad, prices(30.0, -63.0)) == "C" and grade(broad, prices(60.0, -90.0)) == "E"
    thin = funds.holdability({"report": broad}, CALM | {"liquidity": {"dollar_volume_20d": 4e5}})
    assert thin["factors"][2]["score"] == 10 and thin["warnings"]

    # The company's rating hands a fund it knows nothing of to the fund's.
    passed_on = F.holdability({"available": False, "fund": True}, {"market_cap": None}, prices(12.0, -10.0))
    assert passed_on == unread


@pytest.mark.parametrize("market", [None, CALM, ROUGH, prices(70.0, -80.0)])
def test_no_evidence_of_a_riskier_build_ever_raises_a_grade(market):
    def worse(first: str, second: str) -> bool:
        return ORDER.index(first) >= ORDER.index(second)

    plain = grade(read("Example 300 Index ETF", *BROAD), market)
    overlay = grade(read("Example 300 Index ETF", *BROAD, call(-1.7)), market)
    contracts = grade(read("Example 300 Index ETF", swap(1.0), *BILLS), market)
    geared = grade(read("Example 300 Index ETF", *BROAD, swap(2.0)), market)
    assert worse(overlay, plain) and worse(contracts, overlay) and worse(geared, contracts) and geared == "E"
    assert worse(grade(None, market), "C")


ATOM = """<feed><entry><content type="text/xml"><filing-date>2026-09-28</filing-date>
<filing-href>https://www.sec.gov/Archives/edgar/data/1924868/000200032426004973/0002000324-26-004973-index.htm</filing-href>
</content></entry><entry><content><filing-date>2026-06-26</filing-date>
<filing-href>https://www.sec.gov/Archives/edgar/data/1924868/000200032426001111/older-index.htm</filing-href>
</content></entry></feed>"""


async def test_the_sec_lists_fund_tickers_and_serves_the_newest_portfolio_report(store, fund_filings):
    asked: list[str] = []
    report = filed("Example AI ETF", *THEME, series="S000080348")

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.path.endswith("company_tickers_mf.json"):
            listed = [
                [1924868, "S000080348", "C000242695", "CHAT"],
                [1174610, "S000024908", "C000074098", "tqqq"],
            ]
            return httpx.Response(
                200, json={"fields": ["cik", "seriesId", "classId", "symbol"], "data": listed}
            )
        if request.url.path.endswith("browse-edgar"):
            return httpx.Response(
                200, text=ATOM if request.url.params["CIK"] == "S000080348" else "<feed></feed>"
            )
        return httpx.Response(200, content=report)

    sec = Sec(Http("test-agent", transport=httpx.MockTransport(handler)), store, "test-agent")
    assert await sec.fund_lookup("chat") == {
        "cik": "0001924868",
        "series": "S000080348",
        "class": "C000242695",
    }
    assert (await sec.fund_lookup("TQQQ"))["series"] == "S000024908" and await sec.fund_lookup("NVDA") is None
    assert len(asked) == 1  # the list is read once and kept

    found = await sec.fund_report("S000080348")
    assert found["filed"] == "2026-09-28" and found["document"] == report
    assert (
        found["url"] == "https://www.sec.gov/Archives/edgar/data/1924868/000200032426004973/primary_doc.xml"
    )
    assert "type=NPORT-P" in asked[1] and asked[2] == found["url"]
    assert await sec.fund_report("0000320193") is None  # a registrant that files none
    with pytest.raises(SourceError):
        await sec.fund_report("S000080348&owner=x")  # nothing but a series or a registrant is asked after
    assert len(asked) == 4


class Filings:
    """The SEC as the research layer asks it, with what a test puts on file."""

    def __init__(self, engine, monkeypatch, **on_file: Any):
        self.asked: list[tuple[str, str]] = []
        self.on_file = on_file
        for name in ("fund_lookup", "fund_report", "facts", "registrant_tickers"):
            monkeypatch.setattr(engine.sec, name, self._answer(name))

    def _answer(self, name: str):
        async def answer(key: str) -> Any:
            self.asked.append((name, key))
            found = self.on_file.get(name, {}).get(key)
            if isinstance(found, Exception):
                raise found
            return found if name != "registrant_tickers" else found or 1

        return answer


async def test_a_fund_is_known_by_what_it_files_and_a_company_is_never_taken_for_one(engine, monkeypatch):
    research = engine.research
    report = filed("Example AI ETF", *THEME, series="S000080348")
    listed = {"cik": "0001924868", "series": "S000080348", "class": "C1"}
    sec = Filings(
        engine,
        monkeypatch,
        fund_lookup={"CHAT": listed, "ACME": listed},
        fund_report={
            "S000080348": {"filed": "2026-09-28", "url": "u", "document": report},
            "0000884394": {"filed": "2026-11-25", "url": "u", "document": filed("N/A", *BROAD, series="")},
            "0000000007": {"filed": "2026-11-25", "url": "u", "document": report},
        },
        facts={"0001222333": facts(AssetsNet=1.4e11, InvestmentOwnedPercentOfNetAssets=1.0)},
    )
    nothing, no_statements = {"available": False}, {"available": False, "fund": True}

    # An ETF that is one series of a trust has no registrant of its own: the list of fund tickers has it.
    chat = await research.product({"symbol": "CHAT", "cik": None}, None, nothing)
    assert chat["kind"] == "fund" and chat["report"]["equity_count"] == 48 and chat["filed"] == "2026-09-28"
    assert funds.holdability(chat, ROUGH)["grade"] == "B"
    # Read once: a report comes four times a year.
    assert await research.product({"symbol": "CHAT", "cik": None}, None, nothing) == chat
    assert sec.asked == [("fund_lookup", "CHAT"), ("fund_report", "S000080348")]

    # A company whose ticker the fund list has as well (the two lists share a few): its registrant files
    # statements, so nothing of a fund is asked after.
    sec.asked.clear()
    assert (
        await research.product({"symbol": "ACME", "cik": "0000000009"}, {"sic": "3674"}, {"available": True})
        is None
    )
    assert sec.asked == []

    # A registrant that files no statements and is one fund: its own report. One whose newest report is
    # another fund's is a fund all the same, with nothing known of its build.
    old = await research.product({"symbol": "SPY", "cik": "0000884394"}, {"sic": ""}, no_statements)
    assert old["report"]["equity_count"] == 300 and funds.holdability(old, CALM)["grade"] == "A"
    other = await research.product({"symbol": "ZZZ", "cik": "0000000007"}, {"sic": ""}, no_statements)
    assert other == {"kind": "fund", "name": "", "report": None, "filed": None}
    assert funds.holdability(other, CALM)["grade"] == "C"

    # A trust reports as a company does, under an industry code of its own.
    gold = await research.product(
        {"symbol": "GLD", "cik": "0001222333"}, {"sic": "6221"}, {"available": True}
    )
    assert gold["kind"] == "trust" and gold["trust"]["holds"] == "asset" and gold["name"] == "Example Trust"
    # The same code with nothing of a trust in the facts is a company, and is remembered as one.
    sec.on_file["facts"]["0000000008"] = facts(StockholdersEquity=2e9, Revenues=5e9)
    for _ in range(2):
        assert (
            await research.product(
                {"symbol": "BRKR", "cik": "0000000008"}, {"sic": "6221"}, {"available": True}
            )
            is None
        )
    assert sec.asked.count(("facts", "0000000008")) == 1
    # A symbol the SEC has nothing of at all stays what it was.
    assert await research.product({"symbol": "NOPE", "cik": None}, None, nothing) is None


async def test_a_fund_the_sec_cannot_be_asked_about_keeps_what_was_last_read(engine, monkeypatch):
    research, watch = engine.research, {"symbol": "CHAT", "cik": None}
    down = SourceError("sec", "offline", 503)
    sec = Filings(engine, monkeypatch, fund_lookup={"CHAT": down})
    assert await research.product(watch, None, {"available": False}) is None and "funds" in research.errors

    listed = {"cik": "0001924868", "series": "S000080348", "class": "C1"}
    report = {
        "filed": "2026-09-28",
        "url": "u",
        "document": filed("Example AI ETF", *THEME, series="S000080348"),
    }
    sec.on_file.update(fund_lookup={"CHAT": listed}, fund_report={"S000080348": report})
    read_then = await research.product(watch, None, {"available": False})
    assert read_then["report"] and "funds" not in research.errors

    # A week on the SEC does not answer: what was read is what there is.
    engine.store.execute("UPDATE cache SET fetched_at = fetched_at - 30 * 86400 WHERE key LIKE 'product:%'")
    sec.on_file["fund_report"] = {"S000080348": down}
    assert await research.product(watch, None, {"available": False}) == read_then


async def test_the_page_and_the_analyst_get_a_funds_own_rating(engine, monkeypatch):
    listed = {"cik": "0001924868", "series": "S000080348", "class": "C1"}
    report = {
        "filed": "2026-09-28",
        "url": "u",
        "document": filed("Example 300 Index ETF", *BROAD, series="S000080348"),
    }
    Filings(engine, monkeypatch, fund_lookup={"NVDA": listed}, fund_report={"S000080348": report})
    engine.store.add_watch("NVDA", "Example 300 Index ETF", None)
    snapshot = await engine.research.snapshot(engine.store.watch("NVDA"), options=False)
    rated = snapshot["holdability"]
    assert rated["kind"] == "fund" and rated["product"]["name"] == "Example 300 Index ETF"
    assert [factor["name"] for factor in rated["factors"]] == list(funds.WEIGHTS)
    assert (await engine._comparison_context(engine.store.watch("NVDA")))["fund"] is True
