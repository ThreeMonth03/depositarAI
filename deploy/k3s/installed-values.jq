# The values that a release takes over from the last one. The chart refuses names
# that it doesn't read, and older values contain some.
# Remove the old image key after 2027-03-31.
.images |= ((. // {}) | with_entries(
  select(.key == "frontMachineListener" or .key == "office-origin")
))
# Remove after 2027-03-31: every site has released without them. The install
# command replaces the first, and `refresh.user` the last three. settings.py stops
# if the operator hasn't set it.
# The first chart had a fixed Pod label. Keep it across upgrades.
| if .sourceRevision and (has("nameOverride") | not)
  then .nameOverride = "depositarai-shadow" else . end
| del(.catalogStaging, .inputs.antibotStore, .refresh.capacityReader, .refresh.root)
| del(.eligibility.writer, .notice)
# The old chart called its first copy seed even after a promotion.
| if .sourceRevision and (.refresh.firstSlot == null)
  then .refresh.firstSlot = "seed" else . end
