"""Optional helpers that are not part of the match / trajectory pipeline.

    sulci_lines   sulci.json <-> model-browser polylines (`<mesh>.parts.json`)
    remesh        resample a (native surface, sphere) pair to a target vertex count
                  (needs the external `vorpalite` binary from GraphiteThree)

Each module has a command-line entry point declared in pyproject.toml:
    matchmaker-sulci-to-lines, matchmaker-lines-to-sulci, matchmaker-remesh
"""
