# The values that a release takes over from the last one. The chart refuses names
# that it doesn't read, and older values contain some.
# Remove the old image key after 2027-03-31.
.images |= ((. // {}) | with_entries(
  select(.key == "frontMachineListener" or .key == "office-origin")
))
# The first chart had a fixed Pod label. Keep it across upgrades.
| if .sourceRevision and (has("nameOverride") | not)
  then .nameOverride = "depositarai-shadow" else . end
# Remove after 2027-03-31: installed values may still name a staging folder,
# challenge store or refresh folder. Install supplies the folders and store.
# Set refresh.user for capacity checks and withdrawal writes. See the
# retired settings in docs/guide/operations/release.md.
| del(.catalogStaging, .inputs.antibotStore, .refresh.capacityReader, .refresh.root)
| del(.eligibility.writer, .notice)
# The old chart called its first copy seed even after a promotion.
| if .sourceRevision and (.refresh.firstSlot == null)
  then .refresh.firstSlot = "seed" else . end
