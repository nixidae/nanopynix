# The builder of pynix's scan derivations: `scan.py` and the scanner module,
# on an interpreter with pyelftools. Its store path is part of every scan
# derivation, so only a change to these two files or to the interpreter
# reads the paths again; a change elsewhere in pynix does not.
{
  lib,
  runCommand,
  python,
}:
let
  interpreter = python.withPackages (ps: [ ps.pyelftools ]);
in
runCommand "pynix-sbom-scanner"
  {
    passthru.program = "lib/scan.py";
    meta = {
      license = lib.licenses.asl20;
      platforms = lib.platforms.unix;
    };
  }
  ''
    mkdir -p $out/lib
    cp ${../../pynix/src/pynix/_impl/_sbom_embedded.py} $out/lib/_sbom_embedded.py
    {
      echo '#!${interpreter}/bin/python3 -B'
      cat ${./scan.py}
    } > $out/lib/scan.py
    chmod +x $out/lib/scan.py
  ''
