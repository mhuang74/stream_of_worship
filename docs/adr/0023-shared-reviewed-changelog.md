# Publish one reviewed changelog across both sites

Stream of Worship publishes the same bilingual Changelog Entries in the webapp and on the static marketing site. A review PR is the publication boundary because code on main, feature availability, and catalog availability can differ. The approved entries live in a shared workspace package and generate the repository’s English changelog, so both sites can build the archive and the selected homepage highlight from the same revision.

The webapp uses the saved Locale for this editorial copy, as it does for UI text in ADR 0004. Catalog titles and lyrics retain their original wording.
