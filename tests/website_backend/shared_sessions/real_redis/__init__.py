"""The tests that need a real Redis. One job runs them in the website's image.

That image has no pytest. The job names this folder, and
scripts/ci/runner/unittest_proof.py loads each test file in it.
"""
