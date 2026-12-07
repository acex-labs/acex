---
kind: fixed
title: A region no longer replaces the other filters on the site and logical node lists
---
On the logical node list, asking for a region and a site listed every logical node in the region and ignored the site; on the site list, a region ignored the name filter. They now narrow each other: the logical nodes at that site that are also in the region, and the sites in the region whose name contains the text.
