"""Display bounds shared by catalog readers and serving schemas."""

# Keep these values aligned with the catalog normalization limits.
DISPLAY_STRING_LIMITS = {
    "notes": 32_768,
    "remarks": 32_768,
    "process_step": 32_768,
    "resource_name": 512,
    "resource_description": 16_384,
    "resource_url": 2_048,
    "list_item": 512,
}
