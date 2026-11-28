#!/bin/bash
#SBATCH --job-name=gitweave-all
#SBATCH --nodes=4
#SBATCH --ntasks=4
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=2
#SBATCH --mem-per-cpu=2G
#SBATCH --time=03:00:00
#SBATCH --output=logs/gitweave_%j.out
#SBATCH --error=logs/gitweave_%j.err

set -euo pipefail

cd "${SLURM_SUBMIT_DIR:-$(cd "$(dirname "$0")" && pwd)}"
mkdir -p logs results figures

echo "========================================="
echo "SLURM Job ID: ${SLURM_JOB_ID:-local}"
echo "Node:         $(hostname)"
echo "CPUs:         ${SLURM_CPUS_PER_TASK:-4}"
echo "Workdir:      $(pwd)"
echo "Date:         $(date)"
echo "========================================="

# Activate local virtualenv or conda env if present.
if [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate
elif command -v conda >/dev/null 2>&1; then
    eval "$(conda shell.bash hook)"
    conda activate gitweave 2>/dev/null || true
fi

# Pick Python >= 3.12 (override with PYTHON=/path/to/python3.12 if needed).
PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
    for cand in python3.13 python3.12 python3; do
        if command -v "$cand" >/dev/null 2>&1; then
            if "$cand" -c 'import sys; exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
                PYTHON="$(command -v "$cand")"
                break
            fi
        fi
    done
fi

if [ -z "$PYTHON" ]; then
    echo "ERROR: Python >= 3.12 is required (found: $(python3 --version 2>&1))." >&2
    echo "Load a Python 3.12+ module or create a conda/venv environment named 'gitweave' / '.venv'." >&2
    exit 1
fi

# Ensure Matplotlib has a writable cache directory on compute nodes.
export MPLCONFIGDIR="${TMPDIR:-/tmp}/matplotlib-${SLURM_JOB_ID:-$$}"
mkdir -p "$MPLCONFIGDIR"

echo "Python: $($PYTHON --version) ($PYTHON)"
echo "Git:    $(git --version)"

# Install package in editable mode if `gitweave` / dependencies are not yet available.
"$PYTHON" -c "import gitweave, cryptography, matplotlib, pandas" 2>/dev/null \
    || "$PYTHON" -m pip install --user -e ".[dev]" matplotlib pandas

# Clean previous experiment CSVs so re-runs do not duplicate rows.
rm -f results/exp1_divergence.csv \
      results/exp2_incremental.csv \
      results/exp3_gossip_scaling.csv \
      results/exp3_arrivals.csv \
      results/exp4_antientropy.csv \
      results/exp6_multinode.csv \
      results/exp7_security.csv \
      results/exp8_overhead.csv \
      results/exp_resources.csv

echo ""
echo "[1/9] Running exp1_divergence (disjoint + conflict)..."
"$PYTHON" -m experiments.exp1_divergence
"$PYTHON" -m experiments.exp1_divergence --conflict

echo ""
echo "[2/9] Running exp2_incremental..."
"$PYTHON" -m experiments.exp2_incremental

echo ""
echo "[3/9] Running exp3_gossip_scaling (N = 4, 8, 16, 32, 64)..."
"$PYTHON" -m experiments.exp3_gossip_scaling

echo ""
echo "[4/9] Running exp4_antientropy..."
"$PYTHON" -m experiments.exp4_antientropy

echo ""
echo "[5/9] Running exp6_multinode across 4 nodes (disjoint + conflict)..."
srun --nodes=4 --ntasks=4 --ntasks-per-node=1 "$PYTHON" -m experiments.exp6_multinode
srun --nodes=4 --ntasks=4 --ntasks-per-node=1 "$PYTHON" -m experiments.exp6_multinode --conflict

echo ""
echo "[6/9] Running exp7_security..."
"$PYTHON" -m experiments.exp7_security

echo ""
echo "[7/9] Running exp8_overhead..."
"$PYTHON" -m experiments.exp8_overhead

echo ""
echo "[8/9] Running exp_resources..."
"$PYTHON" -m experiments.exp_resources

echo ""
echo "[9/9] Generating summaries and figures..."
"$PYTHON" -m experiments.plot

echo ""
echo "========================================="
echo "All experiments completed at $(date)"
echo "Results in: $(pwd)/results"
echo "Figures in: $(pwd)/figures"
echo "========================================="
