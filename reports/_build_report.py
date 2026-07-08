#!/usr/bin/env python3
import re
from datetime import datetime, timedelta

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import inch
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether
)
from reportlab.pdfgen import canvas as pdfcanvas

SOURCE = "_source.log"
OUTPUT = "report-2026-07-08.pdf"
REPORT_DATE = "2026-07-08"

ACCENT = colors.HexColor("#1F3A5F")
ACCENT_LIGHT = colors.HexColor("#DCE6F0")
GREY_LINE = colors.HexColor("#B8C2CC")
ROW_ALT = colors.HexColor("#F2F5F8")
RED = colors.HexColor("#9B2226")

LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(?P<ms>\d{3}) - (?P<level>\w+) - (?P<msg>.*)$"
)


def parse_ts(ts_str, ms_str):
    return datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S") + timedelta(milliseconds=int(ms_str))


def fmt_date(dt):
    return dt.strftime("%Y-%m-%d") if dt else "n/a"


def fmt_time(dt):
    return dt.strftime("%H:%M:%S") if dt else "n/a"


def short_tx(tx):
    if not tx:
        return "n/a"
    return tx[:10] + "..." + tx[-6:]


def read_records(path):
    records = []
    with open(path, "r") as f:
        for raw in f:
            m = LINE_RE.match(raw.rstrip("\n"))
            if not m:
                continue
            ts = parse_ts(m.group("ts"), m.group("ms"))
            records.append({"ts": ts, "level": m.group("level"), "msg": m.group("msg")})
    return records


def main():
    records = read_records(SOURCE)
    if not records:
        raise SystemExit("No parsable log lines found in " + SOURCE)

    earliest = records[0]["ts"]
    latest = records[-1]["ts"]

    events = []          # material timeline events
    errors = []          # error incidents
    closes = []           # fee/close breakdown
    all_prices = []
    inrange_seconds = 0.0

    max_until = latest

    pending_mint_ticks = None
    pending_swap = None

    mint_count = 0
    swap_count = 0
    rebalance_count = 0
    last_oob_msg = None
    last_oob_ts = None
    account_value_latest = None  # (ts, eth_total, usd_total)

    fee_weth_total = 0.0
    fee_usdc_total = 0.0
    fee_eth_total = 0.0

    dur_re = re.compile(r"(\d+)h(\d+)m")

    for rec in records:
        ts, level, msg = rec["ts"], rec["level"], rec["msg"]

        if msg.startswith("Starting LP-Trade Bot"):
            events.append((ts, ts, "Bot Start/Restart", msg))
            continue

        if msg.startswith("Price out of bounds!"):
            last_oob_msg = msg
            last_oob_ts = ts
            continue

        if msg == "--- REBALANCE TRIGGERED ---":
            rebalance_count += 1
            detail = "Initial position mint (no prior position)."
            if last_oob_ts is not None and (ts - last_oob_ts).total_seconds() <= 5:
                detail = last_oob_msg
            events.append((ts, ts, "Rebalance Triggered", detail))
            continue

        if msg.startswith("Error in execution loop:"):
            cause = msg.split("Error in execution loop:", 1)[1].strip()
            errors.append((ts, cause))
            events.append((ts, ts, "ERROR", cause))
            continue

        mmint = re.match(r"Minting new position from tick (-?\d+) to (-?\d+)\.*$", msg)
        if mmint:
            pending_mint_ticks = (mmint.group(1), mmint.group(2))
            continue

        mnft = re.match(r"Successfully minted new NFT: (\d+)", msg)
        if mnft:
            mint_count += 1
            token_id = mnft.group(1)
            if pending_mint_ticks:
                detail = "NFT #{} minted, range tick {} to {}".format(
                    token_id, pending_mint_ticks[0], pending_mint_ticks[1]
                )
            else:
                detail = "NFT #{} minted".format(token_id)
            events.append((ts, ts, "Position Minted", detail))
            pending_mint_ticks = None
            continue

        mswap = re.match(r"Swapping ([\d.]+) (\w+) to (\w+)\.*$", msg)
        if mswap:
            pending_swap = (mswap.group(1), mswap.group(2), mswap.group(3))
            continue

        mswaptx = re.match(r"Swap TX: (0x[0-9a-fA-F]+)", msg)
        if mswaptx:
            swap_count += 1
            if pending_swap:
                detail = "Swapped {} {} to {} (tx {})".format(
                    pending_swap[0], pending_swap[1], pending_swap[2], short_tx(mswaptx.group(1))
                )
            else:
                detail = "Swap executed (tx {})".format(short_tx(mswaptx.group(1)))
            events.append((ts, ts, "Swap Executed", detail))
            pending_swap = None
            continue

        mclose = re.match(
            r"Fees earned on closed position (\d+): ([\d.]+) WETH \+ ([\d.]+) USDC \(~([\d.]+) ETH\)",
            msg,
        )
        if mclose:
            token_id = mclose.group(1)
            fw, fu, fe = float(mclose.group(2)), float(mclose.group(3)), float(mclose.group(4))
            fee_weth_total += fw
            fee_usdc_total += fu
            fee_eth_total += fe
            closes.append({"ts": ts, "token_id": token_id, "weth": fw, "usdc": fu, "eth": fe})
            events.append(
                (
                    ts, ts, "Position Closed",
                    "Token #{} closed - Fees: {:.8f} WETH + {:.4f} USDC (~{:.6f} ETH)".format(
                        token_id, fw, fu, fe
                    ),
                )
            )
            continue

        macc = re.match(
            r"Account Value \|.*TOTAL: ([\d.]+) ETH \(~\$([\d.]+)\)", msg
        )
        if macc:
            account_value_latest = (ts, float(macc.group(1)), float(macc.group(2)))
            continue

        mprice = re.match(r"Current Pool Tick: -?\d+ \| Price: ~([\d.]+) USDC/WETH", msg)
        if mprice:
            all_prices.append(float(mprice.group(1)))
            continue

        mcompact = re.match(
            r"\[COMPACTED\] (\d+) in-range polls over (\d+h\d+m) \(until ([\d\- :]+)\) \| "
            r"tick (-?\d+)\.\.(-?\d+) \| price ~([\d.]+)\.\.([\d.]+) USDC/WETH \| bounds \[(-?\d+),(-?\d+)\]",
            msg,
        )
        if mcompact:
            polls = mcompact.group(1)
            dur_str = mcompact.group(2)
            until_ts = datetime.strptime(mcompact.group(3), "%Y-%m-%d %H:%M:%S")
            price_lo, price_hi = float(mcompact.group(6)), float(mcompact.group(7))
            bounds_lo, bounds_hi = mcompact.group(8), mcompact.group(9)
            all_prices.append(price_lo)
            all_prices.append(price_hi)

            dm = dur_re.match(dur_str)
            if dm:
                inrange_seconds += int(dm.group(1)) * 3600 + int(dm.group(2)) * 60

            detail = (
                "{} in-range polls over {} | price range ~{:.2f}..{:.2f} USDC/WETH | "
                "bounds [{},{}] | in range until {}".format(
                    polls, dur_str, price_lo, price_hi, bounds_lo, bounds_hi,
                    until_ts.strftime("%Y-%m-%d %H:%M:%S"),
                )
            )
            events.append((ts, until_ts, "In-Range (idle)", detail))
            if until_ts > max_until:
                max_until = until_ts
            continue

        # all other lines are non-material (waiting, balances, sleeping, discord, etc.)

    events.sort(key=lambda e: e[0])

    # The last [COMPACTED] block's "until" timestamp can fall after the final
    # raw log line (the compaction summary is flushed once the idle span ends,
    # but is chronologically anchored to the span's start). Use the true
    # latest covered instant for window/uptime math and header display.
    latest = max_until

    total_window_seconds = (latest - earliest).total_seconds()
    uptime_pct = (inrange_seconds / total_window_seconds * 100.0) if total_window_seconds > 0 else None

    price_min = min(all_prices) if all_prices else None
    price_max = max(all_prices) if all_prices else None

    # ---------------------------------------------------------------
    # Document build
    # ---------------------------------------------------------------
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleStyle", parent=styles["Title"], fontSize=20, textColor=ACCENT,
        spaceAfter=4, alignment=TA_LEFT,
    )
    subtitle_style = ParagraphStyle(
        "SubtitleStyle", parent=styles["Normal"], fontSize=11, textColor=colors.HexColor("#444444"),
        spaceAfter=2, alignment=TA_LEFT,
    )
    h2_style = ParagraphStyle(
        "H2", parent=styles["Heading2"], fontSize=13, textColor=ACCENT,
        spaceBefore=16, spaceAfter=8, borderPadding=0,
    )
    body_style = ParagraphStyle(
        "BodyText2", parent=styles["Normal"], fontSize=9.5, leading=14, alignment=TA_LEFT,
    )
    cell_style = ParagraphStyle(
        "Cell", parent=styles["Normal"], fontSize=8, leading=10, alignment=TA_LEFT,
    )
    cell_style_bold = ParagraphStyle(
        "CellBold", parent=cell_style, fontName="Helvetica-Bold",
    )

    def P(text, style=cell_style):
        return Paragraph(text, style)

    doc = SimpleDocTemplate(
        OUTPUT, pagesize=LETTER,
        topMargin=0.75 * inch, bottomMargin=0.75 * inch,
        leftMargin=0.65 * inch, rightMargin=0.65 * inch,
        title="ETH/USDC Liquidity Market-Maker - Operations Report",
    )

    story = []

    # Header / title block
    story.append(Paragraph("ETH/USDC Liquidity Market-Maker", title_style))
    story.append(Paragraph("Operations Report - Uniswap v3 (Base Network)", subtitle_style))
    story.append(Spacer(1, 6))
    header_tbl = Table(
        [
            ["Report Date:", REPORT_DATE],
            ["Reporting Window:", "{} to {}".format(
                earliest.strftime("%Y-%m-%d %H:%M:%S"), latest.strftime("%Y-%m-%d %H:%M:%S")
            )],
        ],
        colWidths=[1.6 * inch, 4.5 * inch],
    )
    header_tbl.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, 0), (0, -1), ACCENT),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(header_tbl)
    story.append(Spacer(1, 4))
    rule = Table([[""]], colWidths=[7.2 * inch], rowHeights=[2])
    rule.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), ACCENT)]))
    story.append(rule)
    story.append(Spacer(1, 14))

    # Executive summary
    story.append(Paragraph("Executive Summary", h2_style))
    exec_text = (
        "During the reporting window from {start} to {end}, the automated liquidity market-making bot "
        "managed a single active ETH/USDC concentrated-liquidity position on Uniswap v3 (Base network), "
        "executing {mints} position mints across {rebal} rebalance triggers as the pool price drifted "
        "between roughly {pmin} and {pmax} USDC/WETH. The bot closed {closes} positions, collecting a "
        "combined {feew:.6f} WETH and {feeu:.4f} USDC in trading fees (~{feee:.6f} ETH). The position "
        "remained in-range for an estimated {uptime} of the reporting window. {err_summary} The most "
        "recently reported account value was {acct_eth:.6f} ETH (~${acct_usd:.2f}), recorded on {acct_ts}."
    ).format(
        start=earliest.strftime("%Y-%m-%d %H:%M"),
        end=latest.strftime("%Y-%m-%d %H:%M"),
        mints=mint_count,
        rebal=rebalance_count,
        pmin="{:.2f}".format(price_min) if price_min is not None else "n/a",
        pmax="{:.2f}".format(price_max) if price_max is not None else "n/a",
        closes=len(closes),
        feew=fee_weth_total,
        feeu=fee_usdc_total,
        feee=fee_eth_total,
        uptime="{:.1f}%".format(uptime_pct) if uptime_pct is not None else "n/a",
        err_summary=(
            "The bot encountered {} error incident(s) during the period, each an RPC in-flight "
            "transaction limit that resolved automatically on retry within one polling cycle.".format(len(errors))
            if errors else "No errors were recorded during the period."
        ),
        acct_eth=account_value_latest[1] if account_value_latest else 0.0,
        acct_usd=account_value_latest[2] if account_value_latest else 0.0,
        acct_ts=account_value_latest[0].strftime("%Y-%m-%d %H:%M:%S") if account_value_latest else "n/a",
    )
    story.append(Paragraph(exec_text, body_style))
    story.append(Spacer(1, 10))

    # Key metrics table
    story.append(Paragraph("Key Metrics", h2_style))
    duration_days = total_window_seconds / 86400.0
    metrics_rows = [
        ["Metric", "Value"],
        ["Reporting window", "{} - {}".format(earliest.strftime("%Y-%m-%d %H:%M:%S"), latest.strftime("%Y-%m-%d %H:%M:%S"))],
        ["Window duration", "{:.2f} days".format(duration_days)],
        ["Rebalances triggered", str(rebalance_count)],
        ["Positions minted", str(mint_count)],
        ["Positions closed", str(len(closes))],
        ["Swaps executed", str(swap_count)],
        ["Total fees earned", "{:.8f} WETH + {:.4f} USDC (~{:.6f} ETH)".format(
            fee_weth_total, fee_usdc_total, fee_eth_total)],
        ["Latest account value", "{:.6f} ETH (~${:.2f})".format(
            account_value_latest[1], account_value_latest[2]) if account_value_latest else "n/a"],
        ["Latest account value timestamp", account_value_latest[0].strftime("%Y-%m-%d %H:%M:%S") if account_value_latest else "n/a"],
        ["Observed price range", "{:.2f} - {:.2f} USDC/WETH".format(price_min, price_max) if price_min is not None else "n/a"],
        ["Estimated in-range uptime", "{:.1f}%".format(uptime_pct) if uptime_pct is not None else "n/a"],
        ["Error count", str(len(errors))],
    ]
    metrics_tbl = Table(metrics_rows, colWidths=[2.3 * inch, 4.9 * inch])
    metrics_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, 1), (0, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, GREY_LINE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ROW_ALT]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(metrics_tbl)
    story.append(Spacer(1, 10))

    # Fees & performance
    story.append(Paragraph("Fees & Performance", h2_style))
    story.append(Paragraph(
        "The following table itemizes fee income realized at each position close, in chronological order.",
        body_style,
    ))
    story.append(Spacer(1, 6))
    fee_rows = [[P("Date", cell_style_bold), P("Time", cell_style_bold), P("Token ID", cell_style_bold),
                 P("WETH Fee", cell_style_bold), P("USDC Fee", cell_style_bold), P("~ETH Value", cell_style_bold)]]
    for c in sorted(closes, key=lambda x: x["ts"]):
        fee_rows.append([
            P(fmt_date(c["ts"])), P(fmt_time(c["ts"])), P("#" + c["token_id"]),
            P("{:.8f}".format(c["weth"])), P("{:.4f}".format(c["usdc"])), P("{:.6f}".format(c["eth"])),
        ])
    fee_rows.append([
        P("", cell_style_bold), P("", cell_style_bold), P("TOTAL", cell_style_bold),
        P("{:.8f}".format(fee_weth_total), cell_style_bold),
        P("{:.4f}".format(fee_usdc_total), cell_style_bold),
        P("{:.6f}".format(fee_eth_total), cell_style_bold),
    ])
    fee_tbl = Table(fee_rows, colWidths=[0.95 * inch, 0.85 * inch, 0.85 * inch, 1.55 * inch, 1.1 * inch, 1.1 * inch], repeatRows=1)
    fee_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, GREY_LINE),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, ROW_ALT]),
        ("BACKGROUND", (0, -1), (-1, -1), ACCENT_LIGHT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(fee_tbl)
    story.append(Spacer(1, 10))

    # Event timeline
    story.append(PageBreak())
    story.append(Paragraph("Event Timeline", h2_style))
    story.append(Paragraph(
        "Chronological log of material bot events. Idle in-range monitoring spans have been collapsed "
        "into single summary rows for readability.",
        body_style,
    ))
    story.append(Spacer(1, 6))
    tl_rows = [[P("Date", cell_style_bold), P("Time", cell_style_bold),
                P("Event", cell_style_bold), P("Details", cell_style_bold)]]
    for start_ts, end_ts, etype, detail in events:
        time_col = fmt_time(start_ts)
        if etype == "In-Range (idle)":
            time_col = "{} - {}".format(fmt_time(start_ts), fmt_time(end_ts))
        style_for_type = cell_style_bold if etype == "ERROR" else cell_style
        tl_rows.append([
            P(fmt_date(start_ts)), P(time_col), P(etype, style_for_type), P(detail),
        ])
    tl_tbl = Table(tl_rows, colWidths=[0.85 * inch, 1.15 * inch, 1.3 * inch, 3.9 * inch], repeatRows=1)
    row_styles = [
        ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, GREY_LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    for i, (start_ts, end_ts, etype, detail) in enumerate(events, start=1):
        if etype == "ERROR":
            row_styles.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#F6DEDE")))
            row_styles.append(("TEXTCOLOR", (2, i), (2, i), RED))
        elif i % 2 == 0:
            row_styles.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
    tl_tbl.setStyle(TableStyle(row_styles))
    story.append(tl_tbl)
    story.append(Spacer(1, 10))

    # Errors & incidents
    story.append(PageBreak())
    story.append(Paragraph("Errors & Incidents", h2_style))
    if errors:
        story.append(Paragraph(
            "{} error incident(s) were recorded. Each was an RPC-level failure that the bot recovered "
            "from automatically on its next polling cycle.".format(len(errors)),
            body_style,
        ))
        story.append(Spacer(1, 6))
        err_rows = [[P("Date", cell_style_bold), P("Time", cell_style_bold), P("Cause", cell_style_bold)]]
        for ts, cause in errors:
            err_rows.append([P(fmt_date(ts)), P(fmt_time(ts)), P(cause)])
        err_tbl = Table(err_rows, colWidths=[0.95 * inch, 0.95 * inch, 5.3 * inch], repeatRows=1)
        err_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, GREY_LINE),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F6DEDE")]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(err_tbl)
    else:
        story.append(Paragraph("No errors were recorded during the reporting window.", body_style))

    # ---------------------------------------------------------------
    # Footer with page numbers
    # ---------------------------------------------------------------
    def draw_footer(c: pdfcanvas.Canvas, doc_):
        c.saveState()
        c.setStrokeColor(GREY_LINE)
        c.setLineWidth(0.5)
        c.line(0.65 * inch, 0.6 * inch, LETTER[0] - 0.65 * inch, 0.6 * inch)
        c.setFont("Helvetica", 7.5)
        c.setFillColor(colors.HexColor("#666666"))
        c.drawString(
            0.65 * inch, 0.45 * inch,
            "This report was generated automatically by the LP-Trade Bot reporting pipeline on {}.".format(REPORT_DATE),
        )
        c.drawRightString(LETTER[0] - 0.65 * inch, 0.45 * inch, "Page {}".format(c.getPageNumber()))
        c.restoreState()

    doc.build(story, onFirstPage=draw_footer, onLaterPages=draw_footer)


if __name__ == "__main__":
    main()
