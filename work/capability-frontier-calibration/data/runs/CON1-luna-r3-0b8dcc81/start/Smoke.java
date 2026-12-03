public class Smoke {
 public static void main(String[] args) {
  AsyncPermits p=new AsyncPermits(1); var lease=p.acquire().join(); var next=p.acquire();
  if(next.isDone()) throw new AssertionError(); lease.close(); next.join().close();
  if(p.available()!=1) throw new AssertionError(); p.close();
  if(!p.acquire().isCompletedExceptionally()) throw new AssertionError();
  System.out.println("PUBLIC_SMOKE_PASS");
 }
}
