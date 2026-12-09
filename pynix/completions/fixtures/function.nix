# A file that is a function with defaults: completion has to call it.
{
  greeting ? "hello",
  enable ? false,
}:
{
  inherit greeting;
  always = 1;
}
// (if enable then { enabledOnly = 1; } else { disabledOnly = 1; })
