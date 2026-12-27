Check a change with the business analyst and the testers. Argument: a request in words, or a branch / pull request.

Each agent runs with a fresh context: give it the change's file and the branch, not your own opinion of the work.

**A new request (nothing built yet)**
1. Run `functional-reviewer` in mode "before". Save its answer as `docs/changes/<short-name>.md`.
2. Put its questions to Hamid (3 at most, each with the suggested answer). Build only when they are answered.
3. Run `test-designer` on that file; add its table under "Test cases".
4. Build on a branch.

**A finished branch**
1. If it has no file in `docs/changes/`, write one from the pull request and Hamid's words, marked "written afterwards",
   and run `test-designer` on it.
2. Run `functional-reviewer` in mode "after" and `tester`, side by side, each in its own copy of the branch.
3. Fix every **must** gap and every failure; run the agent that found it again. After two rounds, stop and tell Hamid.
4. Put the results in the change's file (verdicts, commit, cases to check by hand) and three lines in the pull request.
5. Tell Hamid in a few lines: ready for staging or not, what was found and fixed, what to check by hand on staging.

A pull request that is only text, or a one-line fix, needs none of this. For risk `money`, all three agents must be
clean before staging. Their verdict never replaces Hamid's merge.
