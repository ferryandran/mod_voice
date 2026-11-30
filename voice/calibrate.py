"""
calibrate.py
------------
Cari threshold verifikasi terbaik untuk VoiceDoor, dan catat semua percobaannya ke MLflow.

Ide:
  1. Untuk tiap orang, sebagian rekaman dipakai untuk ENROLL (bikin voiceprint),
     sisanya disimpan untuk TES. Rekaman tes tidak boleh ikut enroll, kalau ikut
     skornya jadi terlalu bagus (data leakage).
  2. Skor "genuine"  = rekaman tes orang itu vs voiceprint dia sendiri  -> harusnya tinggi
     Skor "impostor" = rekaman orang LAIN vs voiceprint dia             -> harusnya rendah
  3. Coba banyak threshold. Untuk tiap threshold hitung:
       FAR (False Accept Rate) = % impostor yang LOLOS   -> bahaya keamanan
       FRR (False Reject Rate) = % pemilik yang DITOLAK  -> bikin kesal
  4. EER = titik di mana FAR == FRR. Threshold di sekitar situ = titik seimbang.

Dua cara membagi rekaman (--mode):
  loo   (default) leave-one-out: tiap rekaman bergiliran jadi tes, sisanya (n-1) untuk
        enroll. Semua rekaman sempat dites, dan voiceprint-nya hampir sama dengan yang
        dipakai pintu sungguhan. Paling cocok untuk dataset kecil.
  split 50% rekaman untuk enroll, 50% untuk tes, dibagi sekali secara acak (seed tetap).

Jalankan (dari folder voice/, venv aktif):
    pip install -r requirements.txt
    python calibrate.py              # leave-one-out
    python calibrate.py --mode split # pembagian 50/50
    mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5001
lalu buka http://localhost:5001  (port 5000 dipakai server pintu)

Script ini TIDAK mengubah models/enrollments.json - pintu tidak terpengaruh.
"""

from __future__ import annotations

import argparse
import random
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # simpan gambar ke file, tanpa membuka jendela
import matplotlib.pyplot as plt
import mlflow
import numpy as np

from src.embeddings import extract
from src.preprocess import DATA_DIR, AudioProcessingError, scan_dataset
from src.verify import DEFAULT_VERIFY_THRESHOLD, utterance_segments

# ---------------------------------------------------------------- setelan eksperimen

# Folder yang sebenarnya orang yang sama (salah ketik nama saat register).
# ASUMSI - cek dulu! Kalau 'reza' dan 'riza' juga orang yang sama, tambahkan di sini.
# Kalau tidak digabung, rekaman orang yang sama akan dihitung sebagai "impostor"
# dan FAR-nya jadi kelihatan jauh lebih buruk dari kenyataan.
MERGE = {
    "ferr": "ferry",
    "ferryy": "ferry",
    "rizaa": "riza",
}

ENROLL_FRACTION = 0.5   # 50% rekaman tiap orang untuk enroll, 50% untuk tes
MIN_FILES = 4           # orang dengan rekaman lebih sedikit tidak dijadikan target
SEED = 42               # supaya pembagian enroll/tes bisa diulang persis sama
THRESHOLDS = [round(t, 2) for t in np.arange(0.20, 0.81, 0.05)]

TRACKING_URI = "sqlite:///mlflow.db"
EXPERIMENT = "voicedoor-threshold"


# ---------------------------------------------------------------- langkah-langkah

def load_people() -> dict[str, list[Path]]:
    """Baca data/raw/, gabungkan folder duplikat sesuai MERGE."""
    people: dict[str, list[Path]] = defaultdict(list)
    for folder, files in scan_dataset(DATA_DIR).items():
        people[MERGE.get(folder, folder)].extend(files)
    return dict(people)


def embed_file(path: Path) -> np.ndarray | None:
    """Rekaman -> matriks embedding ECAPA (n_potongan x 192). None kalau audionya tidak layak."""
    try:
        _, segments = utterance_segments(path)
    except AudioProcessingError:
        return None
    if not segments:
        return None
    return extract(segments)


def normalize(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v) + 1e-9)


def score(X: np.ndarray, centroid: np.ndarray) -> float:
    """Sama persis dengan verify_segments(): rata-rata cosine similarity."""
    return float((X @ centroid).mean())


def far_frr(genuine: np.ndarray, impostor: np.ndarray, t: float) -> tuple[float, float]:
    far = float((impostor >= t).mean())  # orang lain yang lolos
    frr = float((genuine < t).mean())    # pemilik yang ditolak
    return far, frr


def find_eer(genuine: np.ndarray, impostor: np.ndarray) -> tuple[float, float]:
    """Cari threshold di mana FAR dan FRR paling dekat. Return (eer, threshold)."""
    best = (1.0, 0.0, 0.0)  # (selisih, eer, threshold)
    for t in np.arange(0.0, 1.0, 0.001):
        far, frr = far_frr(genuine, impostor, t)
        if abs(far - frr) < best[0]:
            best = (abs(far - frr), (far + frr) / 2, float(t))
    return best[1], best[2]


def recommended_threshold(genuine: np.ndarray, impostor: np.ndarray, eer_t: float) -> float:
    """Tengah celah antara skor orang lain tertinggi dan skor pemilik terendah.

    Titik EER berada tepat di tepi celah, jadi satu rekaman sedikit berbeda saja sudah
    menggeser hasilnya. Tengah celah memberi jarak aman ke kedua sisi. Kalau tidak ada
    celah (skor bertumpuk), pakai titik EER.
    """
    if genuine.min() > impostor.max():
        return float((genuine.min() + impostor.max()) / 2)
    return eer_t


def plot_scores(genuine, impostor, rec_t, path: Path) -> None:
    """Satu titik = satu percobaan buka pintu. Kanan garis = pintu terbuka."""
    owner, other, navy, muted = "#C0651A", "#2A4FB0", "#1E3A8A", "#6B6457"
    rng = np.random.default_rng(7)
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.axvspan(rec_t, 1.0, color="#EFE6CF", zorder=0)
    ax.scatter(impostor, rng.uniform(-0.2, 0.2, len(impostor)), s=60, color=other,
               edgecolor="white", linewidth=1, zorder=3)
    ax.scatter(genuine, 1 + rng.uniform(-0.2, 0.2, len(genuine)), s=60, color=owner,
               edgecolor="white", linewidth=1, zorder=3)
    ax.axvline(rec_t, color=navy, linewidth=2.5, zorder=4)
    ax.text(rec_t - 0.01, 1.62, f"ambang disarankan {rec_t:.2f}", ha="right", color=navy, fontweight="bold")
    ax.text((rec_t + 1) / 2, 1.38, "PINTU TERBUKA", ha="center", color=muted, fontweight="bold")
    ax.text(0.2, 1.38, "PINTU TETAP TERKUNCI", ha="center", color=muted, fontweight="bold")
    ax.set_yticks([0, 1], [f"Orang lain\n({len(impostor)} percobaan)",
                           f"Pemilik asli\n({len(genuine)} percobaan)"])
    ax.tick_params(axis="y", length=0)
    ax.set_xlim(0, 1)
    ax.set_ylim(-0.5, 1.8)
    ax.set_xlabel("Skor kemiripan suara (0 = beda total, 1 = sama persis)")
    ax.set_title("Setiap titik = 1 percobaan membuka pintu", loc="left", color=navy, fontweight="bold")
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


# ---------------------------------------------------------------- main

def scores_split(embeddings: dict[str, list[np.ndarray]]) -> tuple[list[float], list[float], int]:
    """50/50: sebagian rekaman untuk enroll, sisanya untuk tes genuine."""
    genuine, impostor, n_targets = [], [], 0
    for target, embs in embeddings.items():
        if len(embs) < MIN_FILES:
            print(f"  {target}: cuma {len(embs)} rekaman, tidak dijadikan target (tetap dipakai sebagai impostor)")
            continue
        n_targets += 1
        n_enroll = max(1, int(len(embs) * ENROLL_FRACTION))
        centroid = normalize(np.vstack(embs[:n_enroll]).mean(axis=0))
        genuine += [score(X, centroid) for X in embs[n_enroll:]]
        for other, other_embs in embeddings.items():
            if other != target:
                impostor += [score(X, centroid) for X in other_embs]
    return genuine, impostor, n_targets


def scores_loo(embeddings: dict[str, list[np.ndarray]]) -> tuple[list[float], list[float], int]:
    """Leave-one-out: tiap rekaman bergiliran jadi tes, (n-1) sisanya jadi voiceprint.

    Impostor dibandingkan dengan voiceprint dari SEMUA rekaman target, persis seperti
    pintu sungguhan. Tidak ada kebocoran data: rekaman impostor memang bukan milik target.
    """
    genuine, impostor, n_targets = [], [], 0
    for target, embs in embeddings.items():
        if len(embs) < MIN_FILES:
            print(f"  {target}: cuma {len(embs)} rekaman, tidak dijadikan target (tetap dipakai sebagai impostor)")
            continue
        n_targets += 1
        for i, X in enumerate(embs):
            rest = np.vstack(embs[:i] + embs[i + 1:])
            genuine.append(score(X, normalize(rest.mean(axis=0))))
        full = normalize(np.vstack(embs).mean(axis=0))
        for other, other_embs in embeddings.items():
            if other != target:
                impostor += [score(X, full) for X in other_embs]
    return genuine, impostor, n_targets


def main() -> None:
    parser = argparse.ArgumentParser(description="Kalibrasi threshold VoiceDoor")
    parser.add_argument("--mode", choices=["loo", "split"], default="loo",
                        help="loo = leave-one-out (default), split = 50/50")
    mode = parser.parse_args().mode

    rng = random.Random(SEED)
    people = load_people()

    # 1. Embedding tiap rekaman, dihitung SEKALI saja (ini bagian yang lama)
    print("Menghitung embedding ECAPA... (bisa beberapa menit di CPU)")
    embeddings: dict[str, list[np.ndarray]] = {}
    for name, files in people.items():
        files = sorted(files)
        rng.shuffle(files)
        embs = [e for e in (embed_file(f) for f in files) if e is not None]
        embeddings[name] = embs
        print(f"  {name:<10} {len(embs)} rekaman terpakai")

    # 2-3. Bagi enroll / tes, lalu hitung skor genuine & impostor
    print(f"Mode: {mode}")
    genuine, impostor, n_targets = (scores_loo if mode == "loo" else scores_split)(embeddings)
    if n_targets < 2:
        raise SystemExit("Butuh minimal 2 orang dengan rekaman cukup untuk mengukur impostor.")
    genuine, impostor = np.array(genuine), np.array(impostor)

    eer, eer_t = find_eer(genuine, impostor)
    plot_path = Path("score_distribution.png")
    rec_t = recommended_threshold(genuine, impostor, eer_t)
    plot_scores(genuine, impostor, rec_t, plot_path)

    # 4. Catat ke MLflow
    mlflow.set_tracking_uri(TRACKING_URI)
    mlflow.set_experiment(EXPERIMENT)

    with mlflow.start_run(run_name=f"kalibrasi-{mode}"):
        # PARAMETER = setting yang kita pilih
        mlflow.log_params({
            "mode": mode,
            "enroll_fraction": ENROLL_FRACTION if mode == "split" else "n-1",
            "min_files": MIN_FILES,
            "seed": SEED,
            "jumlah_orang": len(embeddings),
            "jumlah_target": n_targets,
            "merge": str(MERGE),
        })
        # METRIC = hasil yang keluar
        far_now, frr_now = far_frr(genuine, impostor, DEFAULT_VERIFY_THRESHOLD)
        mlflow.log_metrics({
            "EER": eer,
            "EER_threshold": eer_t,
            "ambang_disarankan": rec_t,
            "FAR_threshold_sekarang": far_now,
            "FRR_threshold_sekarang": frr_now,
            "jumlah_tes_genuine": len(genuine),
            "jumlah_tes_impostor": len(impostor),
            "rata2_skor_genuine": float(genuine.mean()),
            "rata2_skor_impostor": float(impostor.mean()),
        })
        # Kurva FAR/FRR: step = ambang x 100 (step 75 = ambang 0.75), dalam persen.
        # Di UI MLflow (tab Model metrics) otomatis jadi grafik garis.
        for t in np.round(np.arange(0.20, 0.901, 0.01), 2):
            far, frr = far_frr(genuine, impostor, float(t))
            mlflow.log_metrics({
                "FAR - orang lain lolos": far * 100,
                "FRR - pemilik ditolak": frr * 100,
            }, step=int(round(t * 100)))

        # ARTIFACT = file hasil
        mlflow.log_artifact(str(plot_path))

        # Satu "child run" per threshold -> di UI jadi tabel yang bisa di-sort
        for t in THRESHOLDS:
            far, frr = far_frr(genuine, impostor, t)
            with mlflow.start_run(run_name=f"t={t:.2f}", nested=True):
                mlflow.log_param("threshold", t)
                mlflow.log_metrics({"FAR": far, "FRR": frr})

    # 5. Ringkasan di terminal
    print()
    print(f"Tes genuine : {len(genuine)}   rata-rata skor {genuine.mean():.3f}")
    print(f"Tes impostor: {len(impostor)}   rata-rata skor {impostor.mean():.3f}")
    print(f"EER         : {eer:.1%} di threshold {eer_t:.3f}")
    print(f"Disarankan  : {rec_t:.3f}  (tengah celah skor orang lain vs pemilik)")
    print(f"Threshold {DEFAULT_VERIFY_THRESHOLD}: FAR {far_now:.1%}  FRR {frr_now:.1%}")
    print()
    print(f"{'threshold':>9}  {'FAR':>6}  {'FRR':>6}")
    for t in THRESHOLDS:
        far, frr = far_frr(genuine, impostor, t)
        print(f"{t:>9.2f}  {far:>6.1%}  {frr:>6.1%}")
    print()
    print("Lihat dashboard: mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5001")


if __name__ == "__main__":
    main()
