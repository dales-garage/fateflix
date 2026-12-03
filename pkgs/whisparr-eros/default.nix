{ whisparr_3 }:
whisparr_3.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [
    ./preserve-container-label.patch
    ./strict-dateless-scenes.patch
  ];
})
