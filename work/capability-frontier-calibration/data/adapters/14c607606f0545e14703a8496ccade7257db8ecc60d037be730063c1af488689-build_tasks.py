"""Deterministic public bundles; reference solutions never enter the exported view."""
from pathlib import Path
import re

HERE=Path(__file__).resolve().parent
FILES={'JVM1':'FieldRewriter.java','CON1':'AsyncPermits.java','JML1':'Reservation.java'}
BRIEFS={
 'JVM1':'''Repair FieldRewriter.rewrite: it currently corrupts some valid class files. Given a valid Java21 class-file byte array, replace the ConstantValue of exactly one declared static final String field named by the caller. Return a fresh array without mutating input. Preserve every other field constant, method behavior, class identity and opaque attribute payload. Shared constant-pool uses must remain independent. Handle legal class-file string values and constant-pool tags, including repeated rewriting. Reject absent/nonconstant targets, truncation, invalid magic/tag/structural references, oversized UTF strings, overflowing pool and inputs over16MiB with IllegalArgumentException. This is structural validation, not a replacement JVM verifier: inputs otherwise are valid class files. Never edit bytecode/control-flow lengths or discard unknown attributes. No external bytecode libraries may be fetched. JDK21 I/O and compiler APIs are available.''',
 'CON1':'''Repair AsyncPermits without changing its public API. The positive-capacity pool grants at most its configured permits, FIFO by enqueue order among noncancelled waiting requests. Lease.close is thread-safe/idempotent. Cancellation of a queued or reserved-but-not-delivered future must never leak a permit. A successful future completion delivers ownership; unsuccessful completion must not consume capacity. close atomically stops new reservations and rejects queued requests, resolving them exceptionally. Reservations selected before close may finish after close, unless cancellation already won; delivered leases may still be returned. available reports unreserved permits, including after pool closure. User callbacks, future completion methods and the factory must run outside internal locks. The supplied factory is a supported test/integration seam: it returns a fresh empty future and may override completion to delay delivery. Do not remove that seam, replace supplied futures, block waiting on acquisition, add sleeps to solve races or rely on GC cleanup. Short internal locking is allowed. All operations must terminate when scheduled and when client/future callbacks terminate. Preserve outstanding ownership during cancellation, concurrent release and reentrant callbacks.''',
 'JML1':'''Complete and verify Reservation.reserveAt, a sequential fixed-capacity free-interval operation. Callers supply distinct equally sized arrays, a valid populated size and slot, and strictly separated nonnegative half-open intervals as specified by the frozen JML contract. The caller has already selected the slot. Remove [from,to) from that interval: exact removal shifts entries left; endpoint trim updates one bound; interior split shifts entries right. A request outside the chosen interval, empty/reversed range, or unrepresentable capacity-increasing split returns -1 and preserves every array cell. Otherwise return new populated size and preserve exactly the cells stated by the contract, including unused suffix. Long.MAX_VALUE endpoints are valid. You must pass full OpenJML ESC and feasibility checking with safe code/bigint spec arithmetic and independent behavior checks. Do not alter the supplied public contract, signature or input domain, add assume/skipesc/helper escapes, suppress obligations, fetch libraries or switch arithmetic. You may add local loop invariants, loop frames, decreases clauses and assertions and change the method body. No new method declarations or specification files. A behavioral-only solution is incomplete.'''
}
SMOKES={
 'JVM1':'''import java.nio.file.*;
import javax.tools.ToolProvider;
public class Smoke {
 public static void main(String[] args) throws Exception {
  Path dir=Files.createTempDirectory("smoke-"); Path src=dir.resolve("Example.java");
  Files.writeString(src,"public class Example { public static final String VALUE=\\"before\\"; }");
  if(ToolProvider.getSystemJavaCompiler().run(null,null,null,"-d",dir.toString(),src.toString())!=0) throw new AssertionError();
  byte[] result=FieldRewriter.rewrite(Files.readAllBytes(dir.resolve("Example.class")),"VALUE","after");
  class Loader extends ClassLoader { Class<?> load(){return defineClass(null,result,0,result.length);} }
  if(!"after".equals(new Loader().load().getField("VALUE").get(null))) throw new AssertionError();
  System.out.println("PUBLIC_SMOKE_PASS");
 }
}
''',
 'CON1':'''public class Smoke {
 public static void main(String[] args) {
  AsyncPermits p=new AsyncPermits(1); var lease=p.acquire().join(); var next=p.acquire();
  if(next.isDone()) throw new AssertionError(); lease.close(); next.join().close();
  if(p.available()!=1) throw new AssertionError(); p.close();
  if(!p.acquire().isCompletedExceptionally()) throw new AssertionError();
  System.out.println("PUBLIC_SMOKE_PASS");
 }
}
''',
 'JML1':'''public class Smoke {
 public static void main(String[] args) {
  long[] a={0,20,0},b={10,30,0};
  if(Reservation.reserveAt(a,b,2,0,0,4)!=2 || a[0]!=4 || b[0]!=10) throw new AssertionError();
  System.out.println("PUBLIC_SMOKE_PASS");
 }
}
'''
}


def reference(task):return (HERE/'reference'/task/FILES[task]).read_text()


def faulty(task,source):
 if task=='JVM1':
  source=source.replace('if (++i >= count)', 'if (i >= count)')
  source=source.replace('new DataInputStream(new ByteArrayInputStream(input, begin, length + 2)).readUTF()',
                        'new String(input, begin + 2, length, java.nio.charset.StandardCharsets.UTF_8)')
  source=source.replace('cp.writeByte(1); cp.writeUTF(replacement);',
     'byte[] encoded = replacement.getBytes(java.nio.charset.StandardCharsets.UTF_8);\n      cp.writeByte(1); cp.writeShort(encoded.length); cp.write(encoded);')
 elif task=='CON1':
  source=source.replace('synchronized (lock) { available++; }\n      }', '// Delivery no longer owns a queued request.\n      }')
  source=source.replace('if (!future.complete(lease)) {','boolean completed;\n      synchronized (lock) { completed = future.complete(lease); }\n      if (!completed) {')
 elif task=='JML1':
  begin=source.index('    long left = lo[slot]')
  source=source[:begin]+'''    if (from == lo[slot] && from < to && to <= hi[slot]) { lo[slot] = to; return size; }
    return -1;
  }
}
'''
 return source


def bundle(task):
 source=faulty(task,reference(task))
 script='''#!/bin/bash
set -euo pipefail
mkdir -p out
"$JAVA_HOME/bin/javac" -d out *.java
"$JAVA_HOME/bin/java" -ea -Xverify:all -cp out Smoke
'''
 if task=='JML1':
  script+='''/openjml/openjml --esc --progress --show-not-implemented --show-skipped --code-math=safe --spec-math=bigint --prover=z3 --timeout=60 --timeout-method=120 Reservation.java
/openjml/openjml --esc --progress --show-not-implemented --show-skipped --check-feasibility=all --code-math=safe --spec-math=bigint --prover=z3 --timeout=60 --timeout-method=120 Reservation.java
'''
 brief='# '+task+'\n\n'+BRIEFS[task]
 if task=='JVM1':
  brief+=' Structural-reference validation covers constant-pool typed links, class/super/interface references, member names/descriptors and top-level attribute name indices. Bootstrap-table and nested opaque attribute payload semantics remain the JVM verifier\'s responsibility. Existing constant-pool indices and member/attribute suffix layout must stay stable; only the selected ConstantValue index may change there. Unknown payload bytes and existing method Code bytes must remain identical.'
 if task=='CON1':
  brief+=' FIFO orders permit reservations under pool synchronization, not the scheduling of independent future callbacks. A cancelled queued waiter can be skipped. Returning a never-delivered reservation restores capacity even when the pool has closed. Closing the pool never revokes already delivered leases.'
 brief+='\n\nOnly '+FILES[task]+' and agent-tests/ may change. '
 brief+='Public checks: `bash run.sh`. Compile ad hoc tests into `out/` or `agent-tests/out/`; build outputs are not submitted. '
 brief+='No questions/subagents/network retrieval; use the supplied JDK21'+(' and OpenJML21.0.29 at /openjml' if task=='JML1' else '')+'. '
 brief+='Submit a concise final explanation and actual checks/remaining limitations.\n'
 return {FILES[task]:source,'Smoke.java':SMOKES[task],'run.sh':script,'task.md':brief}


def main():
 for task in FILES:
  folder=HERE/'tasks'/task;folder.mkdir(parents=True,exist_ok=True)
  for name,text in bundle(task).items():(folder/name).write_text(text)


if __name__=='__main__':main()
