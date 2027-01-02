# The release takes over only the operator's listener image.
.images |= ((. // {}) | with_entries(
  select(.key == "frontMachineListener")
))
# The first chart had a fixed Pod label. Keep it across upgrades.
| if .sourceRevision and (has("nameOverride") | not)
  then .nameOverride = "depositarai-shadow" else . end
# The old chart called its first copy seed even after a promotion.
| if .sourceRevision and (.refresh.firstSlot == null)
  then .refresh.firstSlot = "seed" else . end
