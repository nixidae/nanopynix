{
  outputs =
    { self }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAll =
        f:
        builtins.listToAttrs (
          map (system: {
            name = system;
            value = f system;
          }) systems
        );
      drv =
        system: name:
        derivation {
          inherit name system;
          builder = "/bin/sh";
        };
    in
    {
      packages = forAll (system: {
        default = drv system "default";
        hello = drv system "hello";
        helloWorld = drv system "hw";
      });
      legacyPackages = forAll (system: {
        legacy.nested = drv system "nested";
      });
      apps = forAll (_: {
        tool = {
          type = "app";
          program = "/bin/sh";
        };
      });
      devShells = forAll (system: {
        default = drv system "shell";
        ci = drv system "ci";
      });
      lib.helper = 1;
    };
}
