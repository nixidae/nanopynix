# One attribute's set throws; its siblings must still complete.
{
  good = { one = 1; two = 2; };
  bad = throw "bad set";
  lazyBad = { child = throw "child"; };
}
