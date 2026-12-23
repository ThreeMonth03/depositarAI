# Reduce GitHub's paginated compare responses to the commit facts that
# scripts/ci/github/contribution.py checks for Dependabot pull requests.
{
  total_commits: .[0].total_commits,
  commits: [.[].commits[] | {
    sha,
    author: .author.login,
    committer: .committer.login,
    verified: .commit.verification.verified
  }]
}
