"""Referencing Processor - Apply EEG reference schemes (CAR, CSD/Laplacian, or specific channels).

Supports both .parquet and .fif inputs, integrating seamlessly into Polars and MNE pipelines.
"""
import sys, os, warnings
import polars as pl
import mne

warnings.filterwarnings('ignore', message='.*does not conform to MNE naming conventions.*')

# Einheitliche Logging-Helper (analog zu spectrum_analyzer / baseline_correction)
def log_info(msg: str):    print(f"[referencing] INFO: {msg}")
def log_warning(msg: str): print(f"[referencing] WARNING: {msg}")
def log_error(msg: str):   print(f"[referencing] ERROR: {msg}")

def _apply_mne_reference(raw: mne.io.BaseRaw, ref: str) -> mne.io.BaseRaw:
    """Core referencing logic using MNE."""
    ref_lower = ref.lower().strip()
    
    # 1. Current Source Density / Surface Laplacian (Referenzunabhängig)
    if ref_lower in ('csd', 'laplacian', 'surface_laplacian'):
        log_info("Applying Current Source Density (CSD / Surface Laplacian)...")
        montage = mne.channels.make_standard_montage('standard_1020')
        raw.set_montage(montage, on_missing='ignore', match_case=False, verbose=False)
        try:
            raw = mne.preprocessing.compute_current_source_density(raw, verbose=False)
        except Exception as e:
            log_error(f"CSD computation failed: {e}. Ensure channels have valid 10-20 positions.")
            sys.exit(1)
        return raw

    # 2. Common Average Reference (CAR)
    if ref_lower in ('average', 'car'):
        log_info("Applying Common Average Reference (CAR)...")
        raw.set_eeg_reference('average', verbose=False)
        return raw

    # 3. REST (Reference Electrode Standardization Technique)
    if ref_lower == 'rest':
        log_info("Applying REST reference...")
        montage = mne.channels.make_standard_montage('standard_1020')
        raw.set_montage(montage, on_missing='ignore', match_case=False, verbose=False)
        raw.set_eeg_reference('REST', verbose=False)
        return raw

    # 4. Spezifische Kanal-Referenz (z. B. 'Cz' oder 'A1,A2')
    channels = [c.strip() for c in ref.split(',')] if ',' in ref else ref
    log_info(f"Applying custom channel reference: {channels}")
    raw.set_eeg_reference(channels, verbose=False)
    return raw

def apply_reference_parquet(ip: str, ref: str = 'average') -> str:
    """Process Parquet file: Preserves metadata (time, condition, epoch_id) and updates EEG signals."""
    log_info(f"Loading Parquet: {ip}")
    df = pl.read_parquet(ip)
    
    if df.height == 0:
        log_error("Input dataframe is empty."); sys.exit(1)

    meta_cols = [c for c in df.columns if c in ('time', 'condition', 'epoch_id', 'participant_id', 'sfreq')]
    eeg_cols = [c for c in df.columns if c not in meta_cols]

    if not eeg_cols:
        log_error("No EEG signal channels found in Parquet table."); sys.exit(1)

    # Sampling-Frequenz aus time-Spalte bestimmen
    if 'time' in df.columns and df.height >= 2:
        dt = float(df['time'][1] - df['time'][0])
        sfreq = 1.0 / dt if dt > 0 else 128.0
    else:
        sfreq = 128.0
    
    log_info(f"Found {len(eeg_cols)} EEG channels at {sfreq:.1f} Hz. Preparing MNE container...")

    # Signale in MNE RawArray überführen
    data_matrix = df.select(eeg_cols).to_numpy().T  # Shape: (n_channels, n_samples)
    info = mne.create_info(ch_names=eeg_cols, sfreq=sfreq, ch_types='eeg')
    raw = mne.io.RawArray(data_matrix, info, verbose=False)

    # Referenzierung durchführen
    raw = _apply_mne_reference(raw, ref)

    # Modifizierte Daten zurück in Polars DataFrame schreiben
    ref_data = raw.get_data().T  # Shape: (n_samples, n_channels)
    ref_df = pl.DataFrame(ref_data, schema=eeg_cols)

    # Ursprüngliche Metadaten-Spalten (z.B. condition, time) vorne anfügen
    for col in reversed(meta_cols):
        ref_df.insert_column(0, df[col])

    ref_suffix = "csd" if ref.lower() in ('csd', 'laplacian') else "reref"
    base = os.path.splitext(ip)[0]
    out_file = f"{base}_{ref_suffix}.parquet"

    ref_df.write_parquet(out_file, compression='gzip')
    log_info(f"Output generated: {out_file}")
    return out_file

def apply_reference_fif(ip: str, ref: str = 'average') -> str:
    """Process MNE .fif file."""
    log_info(f"Loading FIF: {ip}")
    try:
        raw = mne.io.read_raw_fif(ip, preload=True, verbose=False)
    except Exception as e:
        log_error(f"Failed to load {ip}: {e}"); sys.exit(1)

    raw = _apply_mne_reference(raw, ref)

    ref_suffix = "csd" if ref.lower() in ('csd', 'laplacian') else "reref"
    base = os.path.splitext(ip)[0]
    out_file = f"{base}_{ref_suffix}.fif"

    raw.save(out_file, overwrite=True, verbose=False)
    log_info(f"Output generated: {out_file}")
    return out_file

def apply_reference(ip: str, ref: str = 'average') -> str:
    """Entry point: Auto-detects .parquet or .fif format."""
    if not os.path.exists(ip):
        log_error(f"File not found: {ip}"); sys.exit(1)

    if ip.endswith('.parquet'):
        return apply_reference_parquet(ip, ref)
    elif ip.endswith('.fif'):
        return apply_reference_fif(ip, ref)
    else:
        log_error(f"Unsupported file format for {ip}. Requires .parquet or .fif"); sys.exit(1)

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("[referencing] Usage: referencing_processor.py <input.parquet | input.fif> [reference=average|csd|channel_name]")
        sys.exit(1)

    input_path = sys.argv[1]
    reference_scheme = sys.argv[2] if len(sys.argv) > 2 else 'average'
    
    out = apply_reference(input_path, ref=reference_scheme)
    print(out)