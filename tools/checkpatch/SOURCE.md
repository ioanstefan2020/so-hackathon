checkpatch.pl, spelling.txt and const_structs.checkpatch copied from
https://github.com/torvalds/linux/tree/master/scripts (GPL-2.0).
Used by tools/lint.sh. Refresh with:
  for f in checkpatch.pl spelling.txt const_structs.checkpatch; do
    curl -fsSL -o $f https://raw.githubusercontent.com/torvalds/linux/master/scripts/$f; done
