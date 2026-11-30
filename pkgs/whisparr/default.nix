{ whisparr_2 }:
whisparr_2.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./preserve-release-title.patch ];
})
