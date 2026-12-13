"""Render dark-theme 3-Way A/B/C SWE-bench_Verified Ablation Chart.

Visualizes:
- Group A: Official SWE-agent/mini-swe-agent v2.4.6
- Group B: AgentRun (Standalone)
- Group C: AgentRun + CodeAtlas v0.21 (Host Read-Only Hybrid Retrieval)
"""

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
    repos = data.get("repo_breakdown") or {}
    total = int(data["total_tasks"])

    bg = "#0d1117"
    panel = "#161b22"
    grid_c = "#263040"
    slate = "#6e7681"
    cyan = "#2ea8ff"
    green = "#2ea043"
    amber = "#d29922"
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

    fig = plt.figure(figsize=(15.5, 7.6), dpi=200)
    gs = fig.add_gridspec(1, 2, width_ratios=[1.35, 1.0], wspace=0.24, top=0.84, bottom=0.13)
    ax1 = fig.add_subplot(gs[0, 0])
    ax2 = fig.add_subplot(gs[0, 1])

    fig.suptitle(
        f"SWE-bench Verified ({total} Real Multi-File Issues): "
        "3-Way A/B/C Controlled Ablation",
        fontsize=15,
        fontweight="bold",
        y=0.96,
        color=fg,
    )
    fig.text(
        0.5,
        0.905,
        f"Model: {data['model']} | Max Steps: {data['max_steps']} | "
        f"Shared Docker: agentrun-swebench:latest | "
        f"CodeAtlas: {data.get('codeatlas_embedding_provider', 'hashing')} | "
        f"Leaked Containers: {data['leaked_containers']}",
        ha="center",
        fontsize=9.5,
        color=muted,
    )

    # Panel 1: Pass Rate Overall & by Repo (3 bars per category)
    repo_keys = list(repos.keys())
    labels = [f"Overall\n({total} issues)"] + [
        f"{rk.split('/')[-1].title()}\n({repos[rk]['total']} issues)" for rk in repo_keys
    ]

    def _rates(group: str) -> list[float]:
        out = [float(summary[group]["pass_rate_pct"])]
        for rk in repo_keys:
            rtot = int(repos[rk]["total"])
            rp = int(repos[rk].get(f"{group}_passed", 0))
            out.append(round((rp / rtot) * 100.0, 1) if rtot else 0.0)
        return out

    r_ms = _rates("miniswe")
    r_ar = _rates("agentrun")
    r_ca = _rates("agentrun_codeatlas")

    x = np.arange(len(labels))
    w = 0.25
    b1 = ax1.bar(x - w, r_ms, w, label="A: Official mini-swe-agent", color=slate)
    b2 = ax1.bar(x, r_ar, w, label="B: AgentRun (Standalone)", color=cyan)
    b3 = ax1.bar(x + w, r_ca, w, label="C: AgentRun + CodeAtlas", color=green)

    max_y = max(r_ms + r_ar + r_ca + [40.0])
    ax1.set_ylim(0, min(115.0, max_y + 24.0))
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=9)
    ax1.set_ylabel("Official SWE-bench Pass Rate (%)", fontsize=10)
    ax1.set_title(
        "End-to-End Issue Resolution Rate (A vs B vs C)", fontsize=11.5, fontweight="bold"
    )
    ax1.grid(axis="y", color=grid_c, linestyle="--", alpha=0.6)
    ax1.set_axisbelow(True)
    ax1.legend(frameon=False, loc="upper right", fontsize=8.8)

    for bars, col in ((b1, "#c9d1d9"), (b2, cyan), (b3, "#56d364")):
        for b in bars:
            h = b.get_height()
            ax1.text(
                b.get_x() + b.get_width() / 2,
                h + 1.5,
                f"{h:.1f}%",
                ha="center",
                va="bottom",
                fontsize=7.8,
                color=col,
                fontweight="bold",
            )

    # Panel 2: Efficiency Comparison (Avg Steps & Avg Tokens/Task)
    eff_labels = ["Avg Steps / Issue", "Avg Tokens / Issue (10k)"]
    g_ms = [
        float(summary["miniswe"]["avg_steps_all"]),
        round((summary["miniswe"]["total_tokens"] / max(total, 1)) / 10000.0, 2),
    ]
    g_ar = [
        float(summary["agentrun"]["avg_steps_all"]),
        round((summary["agentrun"]["total_tokens"] / max(total, 1)) / 10000.0, 2),
    ]
    g_ca = [
        float(summary["agentrun_codeatlas"]["avg_steps_all"]),
        round((summary["agentrun_codeatlas"]["total_tokens"] / max(total, 1)) / 10000.0, 2),
    ]
    xe = np.arange(len(eff_labels))
    e1 = ax2.bar(xe - w, g_ms, w, label="A: mini-swe-agent", color=slate)
    e2 = ax2.bar(xe, g_ar, w, label="B: AgentRun", color=cyan)
    e3 = ax2.bar(xe + w, g_ca, w, label="C: AgentRun + CodeAtlas", color=green)

    max_e = max(g_ms + g_ar + g_ca + [5.0])
    ax2.set_ylim(0, max_e * 1.32)
    ax2.set_xticks(xe)
    ax2.set_xticklabels(eff_labels, fontsize=9.2)
    ax2.set_title("Localization & Token Efficiency", fontsize=11.5, fontweight="bold")
    ax2.grid(axis="y", color=grid_c, linestyle="--", alpha=0.6)
    ax2.set_axisbelow(True)
    ax2.legend(frameon=False, loc="upper right", fontsize=8.5)
    for bars, col in ((e1, "#c9d1d9"), (e2, cyan), (e3, "#56d364")):
        for b in bars:
            h = b.get_height()
            ax2.text(
                b.get_x() + b.get_width() / 2,
                h + max_e * 0.025,
                f"{h:.1f}",
                ha="center",
                va="bottom",
                fontsize=8.2,
                color=col,
                fontweight="bold",
            )

    fig.text(
        0.5,
        0.025,
        f"A (mini-swe): {summary['miniswe']['passed']}/{total} "
        f"({summary['miniswe']['pass_rate_pct']}%) | "
        f"B (AgentRun): {summary['agentrun']['passed']}/{total} "
        f"({summary['agentrun']['pass_rate_pct']}%) | "
        f"C (AgentRun+CodeAtlas): {summary['agentrun_codeatlas']['passed']}/{total} "
        f"({summary['agentrun_codeatlas']['pass_rate_pct']}%) | "
        "Docker --network none + Host Read-Only CodeAtlas Gateway",
        ha="center",
        fontsize=8.8,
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
    print(f"[OK] Rendered 3-way A/B/C SWE-bench chart to {args.output_png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
