from pathlib import Path

import pygit2

from fugue.core.gitops import BranchLock, Repository


def test_lock_shared_by_worktrees(tmp_path: Path) -> None:
    main = tmp_path / "main"
    repo = pygit2.init_repository(str(main), initial_head="main")
    author = pygit2.Signature("Developer", "developer@example.com")
    tree = repo.TreeBuilder().write()
    commit = repo.create_commit("HEAD", author, author, "first", tree, [])
    repo.branches.local.create("other", repo[commit].peel(pygit2.Commit))
    linked = tmp_path / "linked"
    repo.add_worktree("linked", str(linked), repo.branches.local["other"])

    def lock(root: Path) -> BranchLock:
        return BranchLock(Repository(root=root, owner="o", name="r"), "task/1-title")

    lock(linked).take("run-1")
    holder = lock(main).holder()
    assert holder is not None and holder.run_id == "run-1"
    lock(main).release()
    assert lock(linked).holder() is None
