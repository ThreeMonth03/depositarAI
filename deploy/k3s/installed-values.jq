# The values that a release takes over from the last one. The chart refuses names
# that it doesn't read, and older values contain some.
.images |= ((. // {}) | with_entries(select(.key == "office-origin")))
# Remove after 2027-03-31: every site has released without them. `refresh.user`
# replaces the last three. settings.py stops if the operator hasn't set it.
| del(.inputs.antibotStore, .refresh.capacityReader, .eligibility.writer, .notice)
