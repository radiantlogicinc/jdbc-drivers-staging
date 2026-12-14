import java.sql.Driver;

/** Loads a JDBC driver class and prints whether it accepts each URL: "accepts <url> true|false". */
public class Accepts {
  public static void main(String[] args) throws Exception {
    Driver d = (Driver) Class.forName(args[0]).getDeclaredConstructor().newInstance();
    for (int i = 1; i < args.length; i++) {
      System.out.println("accepts " + args[i] + " " + d.acceptsURL(args[i]));
    }
  }
}
