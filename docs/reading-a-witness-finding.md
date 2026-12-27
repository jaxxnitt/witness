# Reading a Witness finding

Witness reviews a pull request by running the old code and the new code, then showing where the results differ. A finding is a prompt to check behaviour, not automatic proof that the change is wrong.

## Start with the difference

- Identify the input or scenario that produced different results.
- Compare the old result with the new result side by side.
- Check whether the difference is a return value, an error, a side effect, or only formatting.
- Read the linked code change to see whether the new behaviour was intended.

## Decide what to do

If the new behaviour is intended, update or add a test that states the new expectation. If it is not intended, reduce the case to the smallest example, fix the code, and rerun Witness. If the result is unstable, check for time, randomness, ordering, network access, or shared state before changing production code.

## Reply on the pull request

Say which case you checked, whether the difference was intended, and which test now covers it. That reply helps the next reviewer trust the finding was handled rather than ignored.
