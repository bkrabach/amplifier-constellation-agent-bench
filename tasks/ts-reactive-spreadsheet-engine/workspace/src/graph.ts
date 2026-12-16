/** Edges point from a formula cell to the cells it read most recently. */
export class DependencyGraph {
  private reads = new Map<string, Set<string>>();
  private users = new Map<string, Set<string>>();

  /**
   * Removing the old reverse edges is just as important as adding new ones:
   * dynamic conditionals must stop being invalidated by their former branch.
   */
  replace(key: string, dependencies: Set<string>): void {
    for (const prior of this.reads.get(key) ?? []) {
      const dependents = this.users.get(prior);
      dependents?.delete(key);
      if (dependents?.size === 0) {
        this.users.delete(prior);
      }
    }
    this.reads.set(key, new Set(dependencies));
    for (const dependency of dependencies) {
      let dependents = this.users.get(dependency);
      if (!dependents) {
        dependents = new Set();
        this.users.set(dependency, dependents);
      }
      dependents.add(key);
    }
  }

  /** Include the source to invalidate an edited formula's old cache too. */
  affected(source: string): Set<string> {
    const found = new Set<string>();
    const queue = [source];
    for (let at = 0; at < queue.length; at++) {
      const key = queue[at];
      if (found.has(key)) {
        continue;
      }
      found.add(key);
      queue.push(...this.users.get(key) ?? []);
    }
    return found;
  }

  clear(): void {
    this.reads.clear();
    this.users.clear();
  }
}
