"""Reject image indexes before Cloud Run deployment; accept single image manifests only."""
import json
import sys
from pathlib import Path

MEDIA_TYPES = {"application/vnd.oci.image.manifest.v1+json",
               "application/vnd.docker.distribution.manifest.v2+json"}

def validate_manifest(manifest):
    if (not isinstance(manifest, dict) or manifest.get("schemaVersion") != 2
            or manifest.get("mediaType") not in MEDIA_TYPES or "manifests" in manifest
            or not isinstance(manifest.get("config"), dict)
            or not isinstance(manifest.get("layers"), list) or not manifest["layers"]):
        raise ValueError("Expected a single platform image manifest, not an image index")
    return manifest["mediaType"]

if __name__ == "__main__":
    print("Verified registry manifest type:", validate_manifest(json.loads(Path(sys.argv[1]).read_text())))
