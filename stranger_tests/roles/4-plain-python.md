# Your role: a plain Python user

Your pipeline is a pandas script: it downloads a public dataset one day at a time, cleans it, and
writes the result. Write that script, then, following only the link, have the script call Sentinel
from code at the end of each run.

The fault to plant: on a later day, rename one column in the cleaned output, run it, and see
whether Sentinel notices.
