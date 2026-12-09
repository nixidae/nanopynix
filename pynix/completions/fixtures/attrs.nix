# Plain nested sets, plus values that must never be forced while completing.
let
  throws = builtins.derivation { };
in
{
  alpha = 1;
  alphabet = "letters";
  beta = {
    gamma = {
      delta = "leaf";
    };
    epsilon = throws;
  };
  pkgs = {
    hello = derivation {
      name = "hello";
      builder = "/bin/sh";
      system = builtins.currentSystem;
    };
    recurse = {
      recurseForDerivations = true;
      inner = "x";
    };
  };
  broken = throw "this attribute throws";
  aborts = abort "this attribute aborts";
}
