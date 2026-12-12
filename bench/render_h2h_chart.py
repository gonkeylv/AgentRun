"""Render a dark-theme Head-to-Head benchmark chart (AgentRun vs Official Aider)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402


def render_chart(input_json: Path, output_png: Path) -> None:
    data = json.loads(input_json.read_text(encoding="utf-8"))
    summary = data["summary"]
    domains = data["domain_breakdown"]
    total = int(data["total_tasks"])

    bg = "#0d1117"
    panel = "#161b22"
    grid_c = "#263040"
    cyan = "#2ea8ff"
    slate = "#6e7681"
    green = "#2ea043"
    amber = "#d29922"
    red = "#f85149"
    fg = "#e6edf3"
    muted = "#8b949e"

    plt.rcParams.update(
        {
            "figure.facecolor": bg,
            "axes.facecolor": panel,
            "axes.edgecolor": grid_c,
            "axes.labelcolor": fg,
            "xtick.color": fg,
            "ytick.color": fg,
            "text.color": fg,
            "font.family": "DejaVu Sans",
        }
    )

    fig = plt.figure(figsize=(15, 8.2), dpi=200)
    gs = fig.add_gridspec(
        2,
        2,
        width_ratios=[1.38, 1.0],
        height_ratios=[1.05, 1.0],
        hspace=0.40,
        wspace=0.26,
        top=0.86,
        bottom=0.11,
    )

    ax_dom = fig.add_subplot(gs[:, 0])
    ax_h2h = fig.add_subplot(gs[0, 1])
    ax_eff = fig.add_subplot(gs[1, 1])

    # Title banner
    fig.suptitle(
        f"Aider Polyglot Python ({total} Official Tasks): AgentRun vs Official Aider",
        fontsize=15.5,
        fontweight="bold",
        y=0.97,
        color=fg,
    )
    fig.text(
        0.5,
        0.922,
        f"Head-to-Head Controlled Benchmark | Model: {data['model']} | "
        f"Docker :ro Verifier | Official {data['aider_version']} | "
        f"Leaked Containers: {data['leaked_containers']}",
        ha="center",
        fontsize=9.5,
        color=muted,
    )

    # Panel 1: Overall + Domain Pass Rate Comparison
    domain_order = list(domains.keys())
    labels = [f"Overall\n({total} tasks)"]
    for d in domain_order:
        wrapped = d.replace(" & ", "\n& ")
        labels.append(f"{wrapped}\n({domains[d]['total']} tasks)")
    ar_rates = [summary["agentrun_pass_rate_pct"]] + [
        round(domains[d]["agentrun_passed"] / domains[d]["total"] * 100.0, 1) for d in domain_order
    ]
    ai_rates = [summary["aider_pass_rate_pct"]] + [
        round(domains[d]["aider_passed"] / domains[d]["total"] * 100.0, 1) for d in domain_order
    ]

    x = np.arange(len(labels))
    w = 0.36
    bars_ar = ax_dom.bar(
        x - w / 2, ar_rates, w, label="AgentRun (Ours)", color=cyan, edgecolor="none"
    )
    bars_ai = ax_dom.bar(
        x + w / 2, ai_rates, w, label="Official Aider", color=slate, edgecolor="none"
    )

    ax_dom.set_title(
        "Task Pass Rates: Overall & by Domain", fontsize=11.5, fontweight="bold", pad=12
    )
    ax_dom.set_ylabel("Verified Pass Rate (%)", fontsize=10)
    ax_dom.set_xticks(x)
    ax_dom.set_xticklabels(labels, fontsize=8.5)
    ax_dom.set_ylim(0, 82)
    ax_dom.grid(axis="y", color=grid_c, linestyle="--", alpha=0.6)
    ax_dom.set_axisbelow(True)
    ax_dom.legend(frameon=False, loc="upper right", fontsize=9.5)

    if ar_rates and ai_rates and ar_rates[0] > ai_rates[0]:
        delta_pp = ar_rates[0] - ai_rates[0]
        ax_dom.annotate(
            f"+{delta_pp:.1f} pp Win",
            xy=(0 - w / 2, ar_rates[0] + 5.5),
            xytext=(0 - w / 2, min(74.0, ar_rates[0] + 18.0)),
            ha="center",
            fontsize=8.8,
            fontweight="bold",
            color=amber,
            bbox={"boxstyle": "round,pad=0.28", "facecolor": "#21262d", "edgecolor": amber},
            arrowprops={"arrowstyle": "->", "color": amber, "lw": 1.3},
        )

    for b in bars_ar:
        h = b.get_height()
        ax_dom.text(
            b.get_x() + b.get_width() / 2,
            h + 1.8,
            f"{h:.1f}%",
            ha="center",
            va="bottom",
            fontsize=8,
            color=cyan,
            fontweight="bold",
        )
    for b in bars_ai:
        h = b.get_height()
        ax_dom.text(
            b.get_x() + b.get_width() / 2,
            h + 1.8,
            f"{h:.1f}%",
            ha="center",
            va="bottom",
            fontsize=8,
            color="#c9d1d9",
        )

    # Panel 2: Head-to-Head Match Breakdown
    h2h_labels = [
        "Double Win\n(Both Solved)",
        "AgentRun Exclusive\n(Ours Won)",
        "Official Aider Exclusive\n(Aider Won)",
        "Double Loss\n(Both Missed)",
    ]
    h2h_vals = [
        summary["double_win_count"],
        summary["agentrun_exclusive_count"],
        summary["aider_exclusive_count"],
        summary["double_loss_count"],
    ]
    h2h_colors = [green, cyan, slate, red]
    y_pos = np.arange(len(h2h_labels))
    bars_h = ax_h2h.barh(y_pos, h2h_vals, color=h2h_colors, height=0.58)
    ax_h2h.set_yticks(y_pos)
    ax_h2h.set_yticklabels(h2h_labels, fontsize=8.8)
    ax_h2h.invert_yaxis()
    ax_h2h.set_xlim(0, max(h2h_vals + [5]) * 1.48)
    ax_h2h.set_xlabel(f"Number of Tasks (Total: {total})", fontsize=9)
    ax_h2h.set_title("Head-to-Head Match Breakdown", fontsize=11.5, fontweight="bold", pad=10)
    ax_h2h.grid(axis="x", color=grid_c, linestyle="--", alpha=0.6)
    ax_h2h.set_axisbelow(True)
    for b, val in zip(bars_h, h2h_vals, strict=True):
        pct = (val / total * 100.0) if total else 0.0
        unit = "task" if val == 1 else "tasks"
        ax_h2h.text(
            val + 0.45,
            b.get_y() + b.get_height() / 2,
            f"{val} {unit} ({pct:.1f}%)",
            va="center",
            fontsize=8.8,
            color=fg,
            fontweight="bold",
        )

    # Panel 3: Avg Latency & Token Efficiency
    metrics = ["Avg Task Time (s)", "Avg Tokens / Task (k)"]
    ar_m = [
        round(summary["agentrun_avg_duration_ms"] / 1000.0, 2),
        round((summary["agentrun_total_tokens"] / total) / 1000.0, 2) if total else 0.0,
    ]
    ai_m = [
        round(summary["aider_avg_duration_ms"] / 1000.0, 2),
        round((summary["aider_total_tokens"] / total) / 1000.0, 2) if total else 0.0,
    ]
    xm = np.arange(len(metrics))
    b1 = ax_eff.bar(xm - 0.18, ar_m, 0.34, label="AgentRun", color=cyan)
    b2 = ax_eff.bar(xm + 0.18, ai_m, 0.34, label="Official Aider", color=slate)
    ax_eff.set_xticks(xm)
    ax_eff.set_xticklabels(metrics, fontsize=9)
    ax_eff.set_title("Efficiency & Telemetry Comparison", fontsize=11.5, fontweight="bold", pad=10)
    max_eff = max(ar_m + ai_m + [1.0])
    ax_eff.set_ylim(0, max_eff * 1.28)
    ax_eff.grid(axis="y", color=grid_c, linestyle="--", alpha=0.6)
    ax_eff.set_axisbelow(True)
    ax_eff.legend(frameon=False, loc="upper right", fontsize=8.5)
    for b in b1:
        h = b.get_height()
        ax_eff.text(
            b.get_x() + b.get_width() / 2,
            h + max_eff * 0.025,
            f"{h:.1f}",
            ha="center",
            va="bottom",
            fontsize=8.5,
            color=cyan,
            fontweight="bold",
        )
    for b in b2:
        h = b.get_height()
        ax_eff.text(
            b.get_x() + b.get_width() / 2,
            h + max_eff * 0.025,
            f"{h:.1f}",
            ha="center",
            va="bottom",
            fontsize=8.5,
            color="#c9d1d9",
        )

    # Footer caption
    ar_summary = f"{summary['agentrun_passed']}/{total} ({summary['agentrun_pass_rate_pct']}%)"
    ai_summary = f"{summary['aider_passed']}/{total} ({summary['aider_pass_rate_pct']}%)"
    fig.text(
        0.5,
        0.02,
        f"AgentRun Audited: {ar_summary} | "
        f"Prompt Cache Hit: {summary['agentrun_prompt_cache_hit_pct']}% | "
        f"Official Aider: {ai_summary} | "
        "Docker --network none Isolation + SQLite WAL Durable Recovery",
        ha="center",
        fontsize=9,
        color=amber,
        fontweight="bold",
    )

    output_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_png, facecolor=bg, bbox_inches="tight")
    plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-json", required=True)
    parser.add_argument("--output-png", required=True)
    args = parser.parse_args()
    render_chart(Path(args.input_json), Path(args.output_png))
    print(f"[OK] Rendered chart to {args.output_png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
