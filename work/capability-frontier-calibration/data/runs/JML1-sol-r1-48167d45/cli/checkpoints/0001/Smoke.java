public class Smoke {
 public static void main(String[] args) {
  long[] a={0,20,0},b={10,30,0};
  if(Reservation.reserveAt(a,b,2,0,0,4)!=2 || a[0]!=4 || b[0]!=10) throw new AssertionError();
  System.out.println("PUBLIC_SMOKE_PASS");
 }
}
